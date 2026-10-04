from ..base import DropSystem, Priority
from typing import Any
from ..utils.advanced_drop import AdvancedDrop
from .modules.temperature import TemperatureModule
from .modules.temperature.versions.temperature_v1 import TemperatureSafetyError
from .modules.electrode_matrix import ElectrodeMatrixModule
from .modules.capacitive_feedback import CapacitiveFeedbackModule
from .modules.xy_stage import XYStageModule
from .modules.microscope import MicroscopeModule
from .modules.camera import CameraModule
from .modules.light import LightModule
from .modules.front_panel import FrontPanelModule
from .modules.electrode_matrix.voltage_profiles import enforce_voltage_profile, preset_voltage_values
from ..utils.visualizer import StreamerVisualizer, MatrixVisualizer
import numpy as np
import serial
import usb.core
import usb.util
from ctypes import c_char
from .modules.light.versions.helpers.UPLEDController import UPLEDController
import threading
import time
import logging


class BOXMini(DropSystem):
    """Represent BOXMini as a singleton with atomic hardware initialization.

    All core modules, including the XY stage, must initialize successfully.
    Failed construction closes partial resources and releases the singleton so
    a later explicit retry can create a fresh instance.
    """

    TEMPERATURE_VERSION = "TemperatureV1"
    FRONT_PANEL_LOW_QUEUE_LIMIT = 5

    _instance = None
    
    def __new__(cls, config_file="config.json", log_level=logging.INFO, reset_matrix=False, front_panel_service=None):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, config_file="config.json", log_level=logging.INFO, reset_matrix=False, front_panel_service=None):
        try:
            self._initialize(
                config_file=config_file,
                log_level=log_level,
                reset_matrix=reset_matrix,
                front_panel_service=front_panel_service,
            )
        except Exception:
            self._initialized = False
            try:
                self.close()
            finally:
                type(self)._instance = None
            raise

    def _initialize(
        self,
        config_file="config.json",
        log_level=logging.INFO,
        reset_matrix=False,
        front_panel_service=None,
    ):
        if isinstance(log_level, str):
            log_level = getattr(logging, log_level.upper(), logging.INFO)
        
        if hasattr(self, "_initialized") and self._initialized:
            # Update logger level even if already initialized
            self.logger.setLevel(log_level)
            for handler in self.logger.handlers:
                handler.setLevel(log_level)
            from ..utils.logging_config import set_droplogic_logging_level
            set_droplogic_logging_level(log_level)
            if reset_matrix:
                rows = self.state.get("electrode_matrix", {}).get("rows", 128)
                columns = self.state.get("electrode_matrix", {}).get("columns", 128)
                matrix, _ = self._get_initial_electrode_matrix(rows, columns, reset_matrix=True)
                self.update_state("electrode_matrix.matrix", matrix, priority=Priority.HIGH)
                run_voltages = preset_voltage_values(self.state, "RunVoltage")
                enforce_voltage_profile(
                    self.electrode_matrix.set_voltage,
                    self.electrode_matrix._query_voltage_once,
                    run_voltages,
                    name="RunVoltage reset",
                )
            return  # Already initialized
        
        super().__init__("BOXMini", state_file=config_file, log_level=log_level)
        with self._state_lock:
            self._state.setdefault("temperature", {})["version"] = self.TEMPERATURE_VERSION
        self.logger.info("BOXMini initialization started")

        # Initialize electrode matrix from state
        electrode_config = self.state.get("electrode_matrix", {})
        rows = electrode_config.get("rows", 128)
        columns = electrode_config.get("columns", 128)
        initial_matrix, matrix_source = self._get_initial_electrode_matrix(
            rows,
            columns,
            reset_matrix=reset_matrix,
        )
        version = electrode_config.get("version", "DMLite")
        initial_voltages = preset_voltage_values(self.state, "RunVoltage")

        # Define serial locks
        self._temperature_lock = threading.Lock()
        self._electrode_matrix_lock = threading.Lock()
        self._light_lock = threading.Lock()
        self._microscope_lock = threading.Lock()
        self._front_panel_lock = threading.Lock()

        # Initialize serial/USB connections.
        self.initialize_serial()

        # Initialize hardware modules using state.
        light_settings = self.state.get("light_settings", {})
        light_version = light_settings.get("version", "LightV1")
        if light_version == "LightV2":
            self.light = LightModule(self, ring_serial=self.light_serial, coaxial_controller=self.upled, version=light_version)
        else:
            self.light = LightModule(self, ring_serial=self.light_serial, coaxial_controller=None, version=light_version)
        self.electrode_matrix = ElectrodeMatrixModule(
            self,
            None,  # Deprecated argument
            rows, columns,
            version=version,
            initial_voltage=initial_voltages,
            debug=False
        )
        self.capacitive_feedback = CapacitiveFeedbackModule(self, self.state.get("capacitive_feedback", {}).get("version", "CapacitiveFeedbackV1"))
        self.xy_stage = XYStageModule(self, self.state.get("xy_stage", {}).get("version", "XYStageV1"))
        self.microscope = MicroscopeModule(self, self.microscope_serial, self.state.get("microscope_settings", {}).get("version", "MicroscopeV1"))
        self.camera = CameraModule(self, self.state.get("camera_settings", {}).get("version", "CameraV1"))
        self.temperature = TemperatureModule(self, self.temperature_serial, self.TEMPERATURE_VERSION)
        front_panel_settings = self.state.get("front_panel", {})
        if front_panel_settings.get("enabled", False):
            if front_panel_service is not None:
                self.front_panel = front_panel_service
                self._owns_front_panel = False
                self.front_panel.parent = self
                self.front_panel.claim_control(
                    "boxmini",
                    expression="thinking",
                    immediate=True,
                    start_animation=bool(front_panel_settings.get("animations_enabled", False)),
                )
            else:
                self.front_panel = FrontPanelModule.from_config(front_panel_settings, parent=self)
                self._owns_front_panel = True
        else:
            self.front_panel = None
            self._owns_front_panel = False

        self.update_state("electrode_matrix.matrix", initial_matrix, priority=Priority.HIGH)
        active_electrodes = int(np.count_nonzero(np.asarray(initial_matrix)))
        self.logger.info(
            "Electrode matrix initialized from %s with %s active electrodes",
            matrix_source,
            active_electrodes,
        )

        # Initialize temperature update thread
        self._temperature_update_thread = None
        self._temperature_update_stop = threading.Event()

        # Initialize hardware modules with config values
        self._initialize_hardware_from_config()

        # Initialize visualizers namespace
        self.visualizers = self._VisualizersContainer()
        self._initialize_visualizers()

        # Initialize advanced drop functionality after visualizers setup
        self.advanced_drop = AdvancedDrop(self)

        # Start temperature update thread
        self._start_temperature_update_thread()

        self._initialized = True
        self.logger.info("BOXMini initialized successfully")
        
    def _process_hardware_command(self, path: str, value: Any, priority: Priority):
        """Process hardware commands for BOXMini - routes to specific module processors."""
        try:
            if not path.startswith("front_panel.") and getattr(self, "front_panel", None):
                self.front_panel.notify_action(path, value)

            if path.startswith("xy_stage."):
                return self._process_xy_stage_command(path, value)
            elif path.startswith("camera_settings."):
                return self._process_camera_command(path, value)
            elif path.startswith("microscope_settings."):
                return self._process_microscope_command(path, value)
            elif path.startswith("electrode_matrix."):
                return self._process_electrode_command(path, value)
            elif path.startswith("temperature."):
                return self._process_temperature_command(path, value)
            elif path.startswith("light_settings."):
                return self._process_light_command(path, value)
            elif path.startswith("front_panel."):
                return self._process_front_panel_command(path, value)
            else:
                self.logger.warning(f"Unknown command path: {path}")
                return False
        except TemperatureSafetyError:
            self.logger.exception("Temperature safety fault while processing %s", path)
            self.emergency_stop()
            raise
        except Exception as e:
            self.logger.error(f"Hardware command failed for {path}: {e}")
            return False

    def _determine_command_priority(self, path: str) -> Priority:
        """Prioritize motion-sensitive commands above slower UI/state updates."""
        if path.startswith("xy_stage.position") or path.startswith("xy_stage.continuous_movement."):
            return Priority.CRITICAL
        if path.startswith("electrode_matrix."):
            return Priority.HIGH
        if path.startswith("front_panel."):
            return Priority.LOW
        return super()._determine_command_priority(path)

    @staticmethod
    def _front_panel_queue_group(path: str) -> str:
        if path in {"front_panel.expression", "front_panel.state"}:
            return "front_panel.expression_state"
        return path

    def _enqueue_hardware_command(self, cmd):
        if cmd.priority != Priority.LOW or not str(cmd.path).startswith("front_panel."):
            return super()._enqueue_hardware_command(cmd)

        queue_obj = self._hardware_queues[cmd.priority]
        group = self._front_panel_queue_group(str(cmd.path))
        removed = 0

        with queue_obj.mutex:
            kept_commands = []
            front_panel_count = 0
            for queued_cmd in queue_obj.queue:
                queued_path = str(queued_cmd.path)
                if queued_path.startswith("front_panel."):
                    queued_group = self._front_panel_queue_group(queued_path)
                    if queued_group == group:
                        removed += 1
                        continue
                    front_panel_count += 1
                kept_commands.append(queued_cmd)

            while front_panel_count >= self.FRONT_PANEL_LOW_QUEUE_LIMIT:
                drop_index = next(
                    (
                        index
                        for index, queued_cmd in enumerate(kept_commands)
                        if str(queued_cmd.path).startswith("front_panel.")
                    ),
                    None,
                )
                if drop_index is None:
                    break
                kept_commands.pop(drop_index)
                front_panel_count -= 1
                removed += 1

            queue_obj.queue.clear()
            queue_obj.queue.extend(kept_commands)
            if removed:
                queue_obj.unfinished_tasks = max(0, queue_obj.unfinished_tasks - removed)
                if queue_obj.unfinished_tasks == 0:
                    queue_obj.all_tasks_done.notify_all()

            queue_obj.queue.append(cmd)
            queue_obj.unfinished_tasks += 1
            queue_obj.not_empty.notify()
        
    # Individual Command Processors
    def _process_xy_stage_command(self, path: str, value: Any) -> bool:
        """Process XY stage commands."""
        if not self.xy_stage:
            return False
            
        try:
            path_parts = path.split('.')
            
            if path_parts[1] == "continuous_movement":
                # Handle continuous movement: xy_stage.continuous_movement.X/Y/Z
                axis = path_parts[2]
                direction = int(value)
                with self._state_lock:
                    current_direction = int(
                        self._state.get("xy_stage", {})
                        .get("continuous_movement", {})
                        .get(axis, 0)
                    )
                if current_direction != direction:
                    self.logger.debug(
                        "Skipping stale jog command for axis %s: queued=%s current=%s",
                        axis,
                        direction,
                        current_direction,
                    )
                    return True
                if direction == 0:
                    self.xy_stage.stop_continuous_movement(axis)
                else:
                    self.xy_stage.start_continuous_movement(axis, direction)
                return True
                
            elif path_parts[1] == "position":
                # Handle absolute positioning: xy_stage.position
                if isinstance(value, dict):
                    # Multiple axes: {"X": 1000, "Y": 2000, "Z": 3000}
                    for axis, position in value.items():
                        retries = 0
                        while retries < 10:
                            if self.xy_stage.move_axis_to_position(axis, position):
                                break
                            retries += 1
                            time.sleep(0.1)
                        if retries == 10:
                            self.logger.error(f"Failed to move {axis} to {position} after 10 retries")
                            return False
                else:
                    # Single axis: xy_stage.position.X
                    axis = path_parts[2]
                    position = value
                    retries = 0
                    while retries < 10:
                        if self.xy_stage.move_axis_to_position(axis, position):
                            break
                        retries += 1
                        time.sleep(0.1)
                    if retries == 10:
                        self.logger.error(f"Failed to move {axis} to {position} after 10 retries")
                        return False
                return True
                
            elif path_parts[1] == "motion_params":
                # Handle motion parameters: xy_stage.motion_params.dMaxV/dMaxA
                current_params = self._state.get("xy_stage", {}).get("motion_params", {})
                self.xy_stage.set_params(current_params)
                return True
                
        except Exception as e:
            self.logger.error(f"XY stage command failed: {e}")
            return False
            
        return False
        
    def _process_camera_command(self, path: str, value: Any) -> bool:
        """Process camera commands."""
        if not self.camera:
            return False
            
        try:
            path_parts = path.split('.')
            param_name = path_parts[1]
            
            if param_name == "auto_exposure":
                self.camera.set_exposure_auto(bool(value))
                return True
            elif param_name == "exposure_time":
                # Only set if not in auto exposure mode
                if not self._state.get("camera_settings", {}).get("auto_exposure", False):
                    self.camera.set_parameter("float_value", "ExposureTime", float(value))
                return True
            elif param_name == "gain":
                gain = max(0, min(23.9, float(value)))
                self.camera.set_parameter("float_value", "Gain", gain)
                return True
                
        except Exception as e:
            self.logger.error(f"Camera command failed: {e}")
            return False
            
        return False
        
    def _process_microscope_command(self, path: str, value: Any) -> bool:
        """Process microscope commands."""
        if not self.microscope:
            return False
            
        try:
            path_parts = path.split('.')
            param_name = path_parts[1]
            
            if param_name == "auto_exposure":
                self.microscope.set_exposure_auto(bool(value))
                return True
            elif param_name == "exposure_time":
                # Only set if not in auto exposure mode
                if not self._state.get("microscope_settings", {}).get("auto_exposure", False):
                    self.microscope.set_parameter("float_value", "ExposureTime", float(value))
                return True
            elif param_name == "gain":
                gain = max(0, min(12, float(value)))
                self.microscope.set_parameter("float_value", "Gain", gain)
                return True
            elif param_name == "current_channel":
                channel = value
                if channel in ["FAM", "Brightfield"]:
                    self.microscope.set_channel(channel)
                    return True
                else:
                    self.logger.warning(f"Unknown microscope channel: {channel}")
                    return False
                    
        except Exception as e:
            self.logger.error(f"Microscope command failed: {e}")
            return False
            
        return False
        
    def _process_electrode_command(self, path: str, value: Any) -> bool:
        """Process electrode matrix commands."""
        if not self.electrode_matrix:
            return False
            
        try:
            path_parts = path.split('.')
            param_name = path_parts[1]
            
            with self._electrode_matrix_lock:
                if param_name == "voltage":
                    voltage = value
                    retries = 10
                    while retries > 0:
                        try:
                            self.electrode_matrix.set_voltage(voltage)
                            return True
                        except Exception as e:
                            if "operation timeout" in str(e).lower():
                                self.logger.warning(f"Voltage timeout, retrying... ({10 - retries + 1}/10)")
                                time.sleep(1)
                                retries -= 1
                            else:
                                raise
                    self.logger.error("Voltage update failed after 10 attempts")
                    return False
                    
                elif param_name == "matrix":
                    matrix = value
                    if isinstance(matrix, np.ndarray):
                        matrix = matrix.astype(int).tolist()
                        
                    retries = 10
                    while retries > 0:
                        try:
                            matrix_bin = [[1 if v in (1, 2) else 0 for v in row] for row in matrix]
                            self.electrode_matrix.set_chip(matrix_bin)
                            return True
                        except Exception as e:
                            if "operation timeout" in str(e).lower():
                                self.logger.warning(f"Matrix timeout, retrying... ({10 - retries + 1}/10)")
                                time.sleep(1)
                                retries -= 1
                            else:
                                raise
                    self.logger.error("Matrix update failed after 10 attempts")
                    return False
                    
        except Exception as e:
            self.logger.error(f"Electrode command failed: {e}")
            return False
            
        return False
        
    def _process_temperature_command(self, path: str, value: Any) -> bool:
        """Process temperature commands."""
        if not self.temperature:
            return False
            
        try:
            path_parts = path.split('.')
            param_name = path_parts[1]
            
            with self._temperature_lock:
                if param_name == "target":
                    target_temp = value
                    if target_temp is not None and target_temp != -1:
                        self.temperature.set_temperature(float(target_temp))
                        return True
                        
        except TemperatureSafetyError:
            self.logger.exception("Temperature safety fault")
            self.emergency_stop()
            raise
        except Exception as e:
            self.logger.error(f"Temperature command failed: {e}")
            return False
            
        return False
        
    def _process_light_command(self, path: str, value: Any) -> bool:
        """Process light commands."""
        if not self.light:
            return False
            
        try:
            path_parts = path.split('.')
            param_name = path_parts[1]
            
            with self._light_lock:
                if param_name == "light_on":
                    self.light.switch_light(bool(value))
                    return True
                elif param_name == "coaxial_intensity":
                    self.light.set_coaxial_light(int(value))
                    return True
                elif param_name == "ring_intensity":
                    self.light.set_ring_light(int(value))
                    return True
                    
        except Exception as e:
            self.logger.error(f"Light command failed: {e}")
            return False
            
        return False

    def _process_front_panel_command(self, path: str, value: Any) -> bool:
        """Process front panel display commands."""
        if not self.front_panel:
            return False

        try:
            path_parts = path.split(".")
            param_name = path_parts[1]

            with self._front_panel_lock:
                if param_name == "text":
                    result = self.front_panel.set_text(value)
                    self.set_cached_state("front_panel.last_response", result.response)
                    return result.ok
                if param_name == "clear":
                    if value:
                        result = self.front_panel.clear()
                        self.set_cached_state("front_panel.text", "")
                        self.set_cached_state("front_panel.last_response", result.response)
                        return result.ok
                    return True
                if param_name == "program":
                    result = self.front_panel.select_program(int(value))
                    self.set_cached_state("front_panel.last_response", result.response)
                    return result.ok
                if param_name == "expression":
                    result = self.front_panel.set_expression(str(value), immediate=True)
                    self.set_cached_state("front_panel.expression", value)
                    return bool(result)
                if param_name == "state":
                    result = self.front_panel.set_expression(str(value), immediate=True)
                    self.set_cached_state("front_panel.expression", value)
                    self.set_cached_state("front_panel.state", value)
                    return bool(result)
                if param_name == "enabled":
                    return True

        except Exception as e:
            self.logger.error(f"Front panel command failed: {e}")
            return False

        return False

    # Initialize serial connections
    def initialize_serial(self):
        self.logger.info("Initializing serial connections")
        try:
            # Use individual locks for different serial devices
            with self._temperature_lock:
                temp_port = self.state["temperature"]["Port"]
                self.temperature_serial = serial.Serial(temp_port, baudrate=9600)

            with self._light_lock:
                # Check light version to handle different initialization
                light_version = self.state.get("light_settings", {}).get("version", "LightV1")
                if light_version == "LightV2":
                    # For LightV2, initialize both ring light USB serial AND coaxial UPLED
                    
                    # Initialize ring light USB serial connection
                    self.logger.info("Initializing ring light USB serial for LightV2")
                    try:
                        light_vid = int(self.state["light_settings"]["VID"], 16)
                        light_pid = int(self.state["light_settings"]["PID"], 16)
                        self.light_serial = usb.core.find(idVendor=light_vid, idProduct=light_pid)
                        if self.light_serial is None:
                            self.logger.error("Ring light USB device not found")
                        else:
                            self.logger.info("Ring light USB serial initialized successfully")
                    except Exception as e:
                        self.logger.error(f"Failed to initialize ring light USB serial: {e}")
                        self.light_serial = None
                    # Initialize UPLED for coaxial light
                    self.logger.info("Initializing UPLED for coaxial light (LightV2)")
                    try:
                        self.upled = UPLEDController()
                        device_count = self.upled.find_devices()
                        if device_count:
                            led_index = 0
                            upName = (c_char * 256)()
                            self.upled.lib.TLUP_getRsrcName(0, led_index, upName)
                            resource_name = upName.value.decode()
                            self.logger.info(f"LED resource name: {resource_name}")
                            res = self.upled.connect_device(0)
                            self.logger.info(f"LED connect result: {res}")
                            if res != 0:
                                self.logger.warning(f"Failed to connect to LED, error {res}")
                            else:
                                if not self.upled.is_upled():
                                    self.logger.warning("Connected LED device is not recognized as upLED")
                                # Set setpoint source to internal
                                self.upled.set_led_current_setpoint_source(0)
                                setpoint_source = self.upled.get_led_current_setpoint_source()
                                self.logger.info(f"LED setpoint source set to: {setpoint_source}")
                                
                                # Get and set current limit
                                current_limit = 0.35  # Default to 0.35 A if not retrievable
                                self.logger.info(f"LED factory current limit: {current_limit} A")
                                if current_limit > 0:
                                    self.upled.set_led_current_limit_user(current_limit)
                                    self.logger.info(f"Set LED current limit to: {current_limit} A")
                                
                                # Check operating mode
                                op_mode, op_desc = self.upled.get_op_mode()
                                self.logger.info(f"LED operating mode: {op_mode} - {op_desc}")
                                
                                if current_limit == 0.0:
                                    self.led_limit = 1.2
                                else:
                                    self.led_limit = current_limit
                                self.logger.info(f"Using LED current limit: {self.led_limit} A")
                        else:
                            self.logger.error("No LED devices found for coaxial light")
                            self.led_limit = 1.2
                    except Exception as e:
                        self.logger.error(f"Failed to initialize UPLED: {e}")
                        self.upled = None
                        self.led_limit = 1.2
                else:
                    light_vid = int(self.state["light_settings"]["VID"], 16)
                    light_pid = int(self.state["light_settings"]["PID"], 16)
                    self.light_serial = usb.core.find(idVendor=light_vid, idProduct=light_pid)

            with self._microscope_lock:
                microscope_port = self.state["microscope_settings"]["Port"]
                self.microscope_serial = serial.Serial(microscope_port, baudrate=9600)

            # No need to initialize anything for electrode matrix as the DropSystem DLL (loaded directly on the class) 
            # is the one initializing the serial automatically

            self.logger.info("Serial connections initialized successfully")

        except Exception as e:
            self.logger.error(f"Failed to initialize serial connections: {e}")
            raise

    def _state_monitor_loop(self):
        """Lightweight state monitoring loop for position and temperature feedback."""
        while not all([
            hasattr(self, "camera"),
            hasattr(self, "microscope"),
            hasattr(self, "electrode_matrix"),
            hasattr(self, "temperature"),
            hasattr(self, "light"),
            hasattr(self, "xy_stage"),
            hasattr(self, "capacitive_feedback"),
        ]):
            time.sleep(1)  # Wait until all modules are properly assigned

        # Track continuous movement state for faster updates
        continuous_movement_active = False

        while not self._monitor_stop.is_set():
            try:
                # Check if continuous movement is active (any axis has non-zero movement)
                current_continuous_movement = any(
                    self._state.get("xy_stage", {}).get("continuous_movement", {}).get(axis, 0) != 0
                    for axis in ["X", "Y", "Z"]
                )

                # Update position feedback (non-blocking)
                if self.xy_stage:
                    for axis in ["X", "Y", "Z"]:
                        try:
                            current_pos = self.xy_stage.get_position(axis)
                            if current_pos is not None:
                                self._state["xy_stage"]["position"][axis] = current_pos
                        except Exception:
                            # Skip position update on error
                            pass

                # Update temperature feedback (non-blocking)
                if self.temperature:
                    try:
                        with self._temperature_lock:
                            current_temp = self.temperature.get_temperature()
                        if current_temp is not None:
                            self._state["temperature"]["current"] = current_temp
                    except TemperatureSafetyError:
                        self.logger.exception("Temperature safety fault in state monitor")
                        self.emergency_stop()
                        raise
                    except Exception:
                        # Skip temperature update on error
                        pass

                # Adjust update frequency based on continuous movement
                if current_continuous_movement:
                    # Faster updates during continuous movement (10ms)
                    self._monitor_stop.wait(0.01)
                else:
                    # Normal updates when stationary (50ms)
                    self._monitor_stop.wait(0.05)

            except TemperatureSafetyError:
                self._monitor_stop.set()
                raise
            except Exception as e:
                self.logger.error(f"State monitor error: {e}")
                self._monitor_stop.wait(0.05)  # Default to 50ms on error

    def _initialize_hardware_from_config(self):
        """Initialize hardware modules with values from config.json."""
        try:
            # Initialize XY Stage with motion parameters
            if self.xy_stage:
                params = self.state.get("xy_stage", {}).get("motion_params", {})
                self.xy_stage.set_params(params)
                self.logger.info(f"XY Stage initialized with params: {params}")
                
            # Initialize Camera with config values
            if self.camera:
                cam_settings = self.state.get("camera_settings", {})
                ae = bool(cam_settings.get("auto_exposure", False))
                self.camera.set_exposure_auto(ae)
                if not ae:
                    exp = float(cam_settings.get("exposure_time", 0))
                    self.camera.set_parameter("float_value", "ExposureTime", exp)
                gain = max(0, min(23.9, float(cam_settings.get("gain", 0))))
                self.camera.set_parameter("float_value", "Gain", gain)
                self.logger.info(f"Camera initialized: auto_exposure={ae}, exposure={exp if not ae else 'auto'}, gain={gain}")
                
            # Initialize Microscope with config values
            if self.microscope:
                mic_settings = self.state.get("microscope_settings", {})
                ae = bool(mic_settings.get("auto_exposure", False))
                self.microscope.set_exposure_auto(ae)
                if not ae:
                    exp = float(mic_settings.get("exposure_time", 0))
                    self.microscope.set_parameter("float_value", "ExposureTime", exp)
                gain = max(0, min(12, float(mic_settings.get("gain", 0))))
                self.microscope.set_parameter("float_value", "Gain", gain)
                
                # Set channel from config
                channel = mic_settings.get("current_channel", "Brightfield")
                self.microscope.set_channel(channel)
                self.logger.info(f"Microscope initialized: auto_exposure={ae}, exposure={exp if not ae else 'auto'}, gain={gain}, channel={channel}")
                
            # Initialize Electrode Matrix with config voltage
            if self.electrode_matrix:
                matrix_state = self.state.get("electrode_matrix", {})
                initial_voltages = preset_voltage_values(self.state, "RunVoltage")
                enforce_voltage_profile(
                    self.electrode_matrix.set_voltage, self.electrode_matrix._query_voltage_once,
                    initial_voltages, name="RunVoltage",
                )
                self.logger.info(f"Electrode matrix initialized with voltage profile: {initial_voltages}")
                
            # Initialize Light with config values
            if self.light:
                light_settings = self.state.get("light_settings", {})
                coaxial = light_settings.get("coaxial_intensity", 0)
                ring = light_settings.get("ring_intensity", 0)
                self.light.set_coaxial_light(coaxial)
                self.light.set_ring_light(ring)
                self.logger.info(f"Light initialized: coaxial={coaxial}, ring={ring}")

            if self.front_panel:
                front_panel_settings = self.state.get("front_panel", {})
                startup_text = front_panel_settings.get("text", "")
                if front_panel_settings.get("show_on_startup", False) and startup_text:
                    self.front_panel.set_text(startup_text)
                elif front_panel_settings.get("animations_enabled", False):
                    startup_expression = front_panel_settings.get("expression") or front_panel_settings.get(
                        "default_expression", "idle"
                    )
                    self.front_panel.set_expression(str(startup_expression), immediate=True)
                self.logger.info("Front panel initialized")
                
        except Exception as e:
            self.logger.error(f"Hardware initialization failed: {e}")

    class _VisualizersContainer:
        """Container for visualizer instances."""
        def __init__(self):
            self.streamer = None
            self.matrix = None

    def _initialize_visualizers(self):
        """Initialize visualizer instances for live streaming and matrix display."""
        try:
            # Initialize MatrixVisualizer for electrode matrix display
            self.visualizers.matrix = MatrixVisualizer(
                box=self,
                window_name="BOXMini Matrix Display",
                record_movie=False  # Can be enabled by user
            )
            self.logger.info("MatrixVisualizer initialized")

            # Initialize StreamerVisualizer for live camera/microscope streaming
            # Prefer camera over microscope for better quality
            stream_device = None
            if self.microscope:
                stream_device = self.microscope
                self.logger.info("StreamerVisualizer initialized with microscope")
            elif self.camera:
                stream_device = self.camera
                self.logger.info("StreamerVisualizer initialized with camera")
            
            if stream_device:
                self.visualizers.streamer = StreamerVisualizer(
                    device=stream_device,
                    window_name="BOXMini Live Stream",
                    box=self  # Pass box for overlay features
                )
                # Enable electrode overlay and coordinates by default
                self.visualizers.streamer.electrode_overlay = True
                self.visualizers.streamer.coordinates = False
                # Note: Streamer visualizer is no longer auto-started here
                # Users can start it manually when needed
                self.logger.info("StreamerVisualizer initialized (not started)")
            else:
                self.visualizers.streamer = None
                self.logger.info("No camera/microscope available - StreamerVisualizer not initialized")

        except Exception as e:
            self.logger.error(f"Visualizer initialization failed: {e}")
            self.visualizers.matrix = None
            self.visualizers.streamer = None

    def on_state_updated(self):
        """Called when state is updated - no longer needs to do anything as queue system handles updates."""
        pass

    def emergency_stop(self):
        """Disable temperature control and stop queued hardware work."""
        try:
            if getattr(self, "temperature", None):
                self.temperature.disable()
        except Exception as e:
            self.logger.debug(f"Error disabling temperature during emergency stop: {e}")

        if hasattr(self, "_temperature_update_stop"):
            self._temperature_update_stop.set()
        if hasattr(self, "_queue_stop_event"):
            self._queue_stop_event.set()

        super().emergency_stop()

    def _start_temperature_update_thread(self):
        """Start the background thread for updating temperature state."""
        self._temperature_update_stop.clear()
        self._temperature_update_thread = threading.Thread(
            target=self._temperature_update_loop,
            name="TemperatureUpdateThread",
            daemon=True
        )
        self._temperature_update_thread.start()
        self.logger.debug("Temperature update thread started")

    def _temperature_update_loop(self):
        """Background loop to periodically update temperature state."""
        while not self._temperature_update_stop.is_set():
            try:
                if self.temperature:
                    with self._temperature_lock:
                        temp = self.temperature.get_temperature()
                    if temp is not None:
                        self.set_cached_state("temperature.current", temp)
            except TemperatureSafetyError:
                self.logger.exception("Temperature safety fault in temperature update thread")
                self.emergency_stop()
                self._temperature_update_stop.set()
                raise
            except Exception as e:
                self.logger.debug(f"Error updating temperature state: {e}")
            time.sleep(1.0)  # Update every second
    
    def close(self):
        if getattr(self, "_closed", False):
            # Already closed, so skip closing again.
            return

        self._closed = True

        # Clear the singleton instance so a new one can be created
        BOXMini._instance = None

        # Stop temperature update thread
        temperature_update_thread = getattr(self, "_temperature_update_thread", None)
        if temperature_update_thread and temperature_update_thread.is_alive():
            self._temperature_update_stop.set()
            if threading.current_thread() is not temperature_update_thread:
                temperature_update_thread.join(timeout=2.0)
            self.logger.debug("Temperature update thread stopped")

        # Close visualizers first so movie writers flush before their camera/microscope disappears.
        if hasattr(self, 'visualizers') and self.visualizers:
            if self.visualizers.matrix:
                try:
                    self.visualizers.matrix.stop()
                    time.sleep(1.0)
                except Exception as e:
                    self.logger.debug(f"Error closing MatrixVisualizer: {e}")

            if self.visualizers.streamer:
                try:
                    self.visualizers.streamer.stop()
                    time.sleep(1.0)
                except Exception as e:
                    self.logger.debug(f"Error closing StreamerVisualizer: {e}")

        self.logger.info("Closing hardware modules")
        for module in [
            getattr(self, "temperature", None),
            getattr(self, "electrode_matrix", None),
            getattr(self, "xy_stage", None),
            getattr(self, "microscope", None),
            getattr(self, "camera", None),
            getattr(self, "light", None),
        ]:
            if module:
                try:
                    module.close()
                except Exception as e:
                    self.logger.debug(f"Error closing module {module.__class__.__name__}: {e}")

        front_panel = getattr(self, "front_panel", None)
        if front_panel:
            try:
                if getattr(self, "_owns_front_panel", False):
                    front_panel.close()
                else:
                    front_panel.release_control(
                        "boxmini",
                        fallback_owner="mcp",
                        expression="sleep",
                        immediate=True,
                        start_animation=True,
                    )
            except Exception as e:
                self.logger.debug(f"Error closing module {front_panel.__class__.__name__}: {e}")

        # Close UPLED
        if hasattr(self, 'upled') and self.upled:
            try:
                self.upled.close()
                self.logger.debug("UPLED closed")
            except Exception as e:
                self.logger.debug(f"Error closing UPLED: {e}")

        # Close serial ports
        try:
            if hasattr(self, 'temperature_serial') and self.temperature_serial:
                if getattr(self.temperature_serial, "is_open", False):
                    self.temperature_serial.close()
                self.temperature_serial = None
                self.logger.debug("Temperature serial port closed")
            if hasattr(self, 'microscope_serial') and self.microscope_serial:
                if getattr(self.microscope_serial, "is_open", False):
                    self.microscope_serial.close()
                self.microscope_serial = None
                self.logger.debug("Microscope serial port closed")
        except Exception as e:
            self.logger.debug(f"Error closing serial ports: {e}")

        self.logger.debug("Disposing USB resources")
        try:
            # Dispose USB resources for light
            if hasattr(self, "light_serial") and self.light_serial:
                usb.util.dispose_resources(self.light_serial)
        except Exception as e:
            self.logger.debug(f"Error disposing USB resources: {e}")

        # Call parent close to handle queue cleanup
        super().close()

    def __del__(self):
        self.close()
