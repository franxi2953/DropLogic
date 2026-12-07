import os
import sys
from ctypes import *
import numpy as np
import cv2
import time
import threading
from droplogic.utils.logging_config import setup_droplogic_logger
from droplogic.hardware.modules.camera.frame_acquisition import FrameAcquisition

# Dynamically inject the vendored mvs_camera Python wrappers
from droplogic.utils.native_runtime import inject_vendor_python_path
_local_fallback = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "..", "vendors_bin", "camera"))
inject_vendor_python_path("camera", _local_fallback)

# Now we can import the MVS Python SDK (mvs_camera folder must have __init__.py)
from mvs_camera import *

class CameraV1:
    """Implementation for Camera Version 1 (Hikvision Camera) with error handling."""

    def __init__(self, parent, device_index=0):
        self.capture_lock = threading.RLock()
        self.logger = setup_droplogic_logger(
            'droplogic.hardware.camera.v1',
            console_output=False,
        )
        if device_index == 0:
            self.logger.info("Initializing camera module...")
        elif device_index == 1:
            self.logger.info("Initializing microscope camera module...")
        self.device_index = device_index
        self.parent = parent
        self.cam = None
        self._is_grabbing = False
        self._closed = False
        self.last_frame_metadata = {}
        self.acquisition = None

        try:
            self.device_list = self.enum_devices()
            self.open_camera(device_index)
            self.logger.info("Camera initialized and powered on.")
        except Exception as e:
            self.logger.error(f"Failed to initialize camera {device_index}: {e}")
            self.close()
            raise  

    def enum_devices(self):
        """Enumerates available cameras."""
        try:
            tlayerType = MV_GIGE_DEVICE | MV_USB_DEVICE | MV_UNKNOW_DEVICE
            device_list = MV_CC_DEVICE_INFO_LIST()
            ret = MvCamera.MV_CC_EnumDevices(tlayerType, device_list)

            if ret != 0:
                raise RuntimeError(f"Failed to enumerate devices: {parse_mvs_error(ret)}")

            if device_list.nDeviceNum == 0:
                return None  # No cameras found

            return device_list
        except Exception as e:
            self.logger.error(f"Camera enumeration failed: {e}")
            self.close()
            raise  

    def open_camera(self, device_index=0):
        """Opens the selected camera."""
        self.logger.info(f"Initializing camera {device_index}")
        last_error = None
        # GigE cameras can briefly return MV_E_PARAMETER while their transport
        # layer is settling after another process closes a handle. Re-enumerate
        # and retry only this transient class of open failure; never spin on a
        # missing device or an unrelated SDK error.
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            self._closed = False
            try:
                self.device_list = self.enum_devices()
                if self.device_list is None:
                    raise RuntimeError("No cameras found")
                device_count = int(self.device_list.nDeviceNum)
                if device_index < 0 or device_index >= device_count:
                    raise IndexError(
                        f"Camera index {device_index} unavailable; enumerated {device_count} device(s)"
                    )

                self.cam = MvCamera()
                st_device_info = cast(
                    self.device_list.pDeviceInfo[device_index],
                    POINTER(MV_CC_DEVICE_INFO),
                ).contents
                ret = self.cam.MV_CC_CreateHandle(st_device_info)
                if ret != 0:
                    raise RuntimeError(f"Failed to create camera handle: {parse_mvs_error(ret)}")

                ret = self.cam.MV_CC_OpenDevice(MV_ACCESS_Exclusive, 0)
                if ret != 0:
                    raise RuntimeError(f"Failed to open camera: {parse_mvs_error(ret)}")

                # Ensure manual exposure mode is enabled
                self.set_exposure_auto(False)

                # Start grabbing
                ret = self.cam.MV_CC_StartGrabbing()
                if ret != 0:
                    raise RuntimeError(f"Failed to start grabbing: {parse_mvs_error(ret)}")
                self._is_grabbing = True
                self.acquisition = FrameAcquisition(
                    self._read_preview_frame,
                    name=f"CameraCapture-{device_index}",
                )
                self.logger.info(
                    f"Started grabbing on camera {device_index} (attempt {attempt}/{max_attempts})"
                )
                return
            except Exception as exc:
                last_error = exc
                self.logger.error(
                    f"Failed to open camera {device_index} on attempt "
                    f"{attempt}/{max_attempts}: {exc}"
                )
                self._release_handle()
                transient = "Incorrect parameter" in str(exc)
                if not transient or attempt >= max_attempts:
                    raise
                time.sleep(0.75 * attempt)

        if last_error is not None:
            raise last_error

    def _release_handle(self):
        """Stop, close, and destroy a partially opened SDK handle."""
        camera = getattr(self, "cam", None)
        self._is_grabbing = False
        self.cam = None
        if camera is None:
            return
        try:
            camera.MV_CC_StopGrabbing()
        except Exception:
            pass
        try:
            camera.MV_CC_CloseDevice()
        except Exception:
            pass
        try:
            camera.MV_CC_DestroyHandle()
        except Exception:
            pass

    def set_exposure_auto(self, enable=False):
        with self.capture_lock:
            return self._set_exposure_auto_locked(enable)

    def _set_exposure_auto_locked(self, enable=False):
        """Enables or disables auto exposure mode."""
        try:
            # print(f"[INFO] Setting auto exposure to {'ON' if enable else 'OFF'}")
            mode = 2 if enable else 0  # 2 = Auto, 1 = Manual
            ret = self.cam.MV_CC_SetEnumValue("ExposureAuto", mode)
            # print(f"[INFO] Auto exposure set to {'ON' if enable else 'OFF'}")
            if ret != 0:
                pass
                # raise RuntimeError(f"Failed to set auto exposure to {'ON' if enable else 'OFF'}: {parse_mvs_error(ret)}")
        except Exception as e:
            # print(f"[ERROR] Failed to set auto exposure: {e}")
            pass  

    def set_parameter(self, param_type, node_name, node_value):
        with self.capture_lock:
            return self._set_parameter_locked(param_type, node_name, node_value)

    def _set_parameter_locked(self, param_type, node_name, node_value):
        """Sets camera parameters like exposure time, gain, resolution, frame rate."""
        try:
            if param_type == "float_value":
                ret = self.cam.MV_CC_SetFloatValue(node_name, float(node_value))
            elif param_type == "int_value":
                ret = self.cam.MV_CC_SetIntValue(node_name, int(node_value))
            elif param_type == "enum_value":
                ret = self.cam.MV_CC_SetEnumValue(node_name, node_value)
            else:
                pass

            if ret != 0:
                # raise RuntimeError(f"Failed to set {node_name}: {parse_mvs_error(ret)}")
                pass

        except Exception as e:
            pass  

    def get_parameter(self, param_type, node_name):
        with self.capture_lock:
            return self._get_parameter_locked(param_type, node_name)

    def _get_parameter_locked(self, param_type, node_name):
        """Gets a camera parameter value."""
        try:
            if param_type == "float_value":
                st_param = MVCC_FLOATVALUE()
                ret = self.cam.MV_CC_GetFloatValue(node_name, st_param)
                if ret != 0:
                    raise RuntimeError(f"Failed to get {node_name}: {parse_mvs_error(ret)}")
                return st_param.fCurValue

            elif param_type == "int_value":
                st_param = MVCC_INTVALUE()
                ret = self.cam.MV_CC_GetIntValue(node_name, st_param)
                if ret != 0:
                    raise RuntimeError(f"Failed to get {node_name}: {parse_mvs_error(ret)}")
                return st_param.nCurValue

            elif param_type == "enum_value":
                st_param = MVCC_ENUMVALUE()
                ret = self.cam.MV_CC_GetEnumValue(node_name, st_param)
                if ret != 0:
                    raise RuntimeError(f"Failed to get {node_name}: {parse_mvs_error(ret)}")
                return st_param.nCurValue

        except Exception as e:
            # print(f"[ERROR] Failed to retrieve parameter {node_name}: {e}")
            # self.close()
            return None

    def _clear_image_buffer(self):
        clear = getattr(self.cam, "MV_CC_ClearImageBuffer", None)
        if callable(clear):
            return clear()
        wrapper = sys.modules.get(type(self.cam).__module__)
        dll = getattr(wrapper, "MvCamCtrldll", None)
        clear = getattr(dll, "MV_CC_ClearImageBuffer", None)
        if clear is None:
            raise RuntimeError(
                "Camera SDK cannot clear buffered images; update MVS before measurement capture"
            )
        clear.argtypes = [c_void_p]
        clear.restype = c_uint
        return clear(self.cam.handle)

    def capture_fresh_frame(self, exposure_time, timeout_seconds=10.0):
        acquisition = getattr(self, "acquisition", None)
        if acquisition is None:
            return self._capture_fresh_frame_direct(exposure_time, timeout_seconds)
        exposure_seconds = float(exposure_time) / 1_000_000.0
        timeout = max(float(timeout_seconds), 2 * exposure_seconds + 5.0) + 2.0
        packet = acquisition.capture_fresh(
            lambda: self._capture_fresh_frame_direct(exposure_time, timeout_seconds),
            timeout=timeout,
        )
        evidence = {**packet.metadata, "frame_id": packet.frame_id}
        self.last_frame_metadata = dict(evidence)
        return np.array(packet.image, copy=True), evidence

    def frame_after(self, sequence: int, timeout_seconds: float = 2.0):
        """Return a new complete frame packet, or None on timeout."""
        acquisition = getattr(self, "acquisition", None)
        if acquisition is None:
            return None
        return acquisition.latest_after(sequence, timeout_seconds)

    def acquisition_status(self):
        acquisition = getattr(self, "acquisition", None)
        return {
            "available": acquisition is not None,
            "sequence": acquisition.sequence if acquisition is not None else 0,
            "measurement_active": acquisition.measurement_active if acquisition is not None else False,
        }

    def _read_preview_frame(self):
        frame = self._capture_image_sdk(timeout_ms=1000)
        return frame, dict(self.last_frame_metadata)

    def _capture_fresh_frame_direct(self, exposure_time, timeout_seconds=10.0):
        """Return a complete post-boundary exposure and its provenance.

        The SDK queue is cleared while acquisition is running. One in-flight
        frame is discarded and the following frame is returned, preventing a
        preview buffered under the previous channel/exposure from being saved.
        """
        exposure_seconds = float(exposure_time) / 1_000_000.0
        if not np.isfinite(exposure_seconds) or exposure_seconds <= 0:
            raise ValueError("exposure_time must be a positive number of microseconds")
        timeout = max(float(timeout_seconds), 2 * exposure_seconds + 5.0)
        with self.capture_lock:
            actual = self.get_parameter("float_value", "ExposureTime")
            if actual is None or abs(float(actual) - float(exposure_time)) > max(
                10, float(exposure_time) * 0.01
            ):
                raise RuntimeError(
                    f"Exposure readback mismatch: requested={exposure_time} us, actual={actual} us"
                )
            if not self._is_grabbing:
                ret = self.cam.MV_CC_StartGrabbing()
                if ret != 0:
                    raise RuntimeError(
                        f"Cannot start fresh acquisition: {parse_mvs_error(ret)}"
                    )
                self._is_grabbing = True
            ret = self._clear_image_buffer()
            if ret != 0:
                raise RuntimeError(
                    f"Cannot clear stale camera frames: {parse_mvs_error(ret)}"
                )
            boundary_unix = time.time()
            boundary = time.monotonic()
            deadline = boundary + timeout
            records = []
            arrivals = []
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Fresh camera acquisition exceeded {timeout:.2f}s "
                        f"after discarding {len(records)} frames"
                    )
                capture = (
                    self._capture_image_sdk
                    if getattr(self, "acquisition", None) is not None
                    else self.capture_image
                )
                frame = capture(timeout_ms=max(1, int(remaining * 1000)))
                if frame is None:
                    raise TimeoutError(
                        f"No fresh camera frame within {timeout:.2f}s "
                        f"(exposure={exposure_time} us)"
                    )
                records.append(dict(self.last_frame_metadata))
                arrivals.append(time.monotonic())
                if len(records) < 2:
                    continue
                elapsed = time.monotonic() - boundary
                if elapsed + 0.01 < exposure_seconds:
                    continue
                if arrivals[-1] - arrivals[-2] + 0.01 < exposure_seconds:
                    continue
                if records[-2].get("frame_number") == records[-1].get("frame_number"):
                    continue
                break
            frame_exposure = records[-1].get("frame_exposure_time_us", 0)
            if frame_exposure > 0 and abs(frame_exposure - float(exposure_time)) > max(
                10, float(exposure_time) * 0.01
            ):
                raise RuntimeError(
                    "Frame exposure differs from requested preset: "
                    f"frame={frame_exposure} us, requested={exposure_time} us"
                )
            return frame, {
                "source": "microscope" if self.device_index == 1 else "camera",
                "freshness": "running_clear_discard_first",
                "acquisition_started_unix": boundary_unix,
                "received_unix": time.time(),
                "elapsed_seconds": elapsed,
                "exposure_time_us": float(actual),
                "discarded_frames": len(records) - 1,
                **records[-1],
            }

    def capture_image(
        self,
        save_path="results/0.bmp",
        display=False,
        save=False,
        timeout_ms=30000,
    ):
        acquisition = getattr(self, "acquisition", None)
        if acquisition is None:
            return self._capture_image_sdk(save_path, display, save, timeout_ms)
        sequence = acquisition.sequence
        packet = acquisition.latest_after(sequence, max(0, timeout_ms) / 1000.0)
        if packet is None:
            return None
        image = np.array(packet.image, copy=True)
        self.last_frame_metadata = {**packet.metadata, "frame_id": packet.frame_id}
        if save:
            from droplogic.output_paths import output_path
            save_path = str(output_path("captures", save_path))
            os.makedirs(os.path.dirname(save_path), exist_ok=True)
            cv2.imwrite(save_path, image)
        if display:
            cv2.imshow("Captured Image", image)
            cv2.waitKey(1)
        return image

    def _capture_image_sdk(
        self,
        save_path="results/0.bmp",
        display=False,
        save=False,
        timeout_ms=30000,
    ):
        """Fetches the latest frame from the already‐running grab loop.

        Parameters:
            save_path (str): Path where the image should be saved (if `save=True`).
            display (bool): Whether to display the captured image.
            save (bool): Whether to save the image to a file.

        Returns:
            np.ndarray: The captured image as a NumPy array, or None on timeout/format error.
        """
        with self.capture_lock:
            try:
                # Ensure the path is absolute if saving
                if save:
                    from droplogic.output_paths import output_path
                    save_path = str(output_path("captures", save_path))

                # Prepare output directory
                if save:
                    output_dir = os.path.dirname(save_path)
                    os.makedirs(output_dir, exist_ok=True)

                # Allocate and zero the frame info struct
                stFrameInfo = MV_FRAME_OUT_INFO_EX()
                memset(byref(stFrameInfo), 0, sizeof(stFrameInfo))

                # Allocate the image buffer
                nDataSize = self.get_parameter("int_value", "PayloadSize")
                if nDataSize is None:
                    # Camera is likely closed/disconnected, return None silently
                    return None
                pData = (c_ubyte * nDataSize)()

                # Grab one frame from the ongoing acquisition
                ret = self.cam.MV_CC_GetOneFrameTimeout(
                    pData, nDataSize, stFrameInfo, int(timeout_ms)
                )
                if ret != 0:
                    # print(f"[WARN] Frame timeout or error: {parse_mvs_error(ret)}")
                    return None

                self.last_frame_metadata = {
                    "frame_number": int(getattr(stFrameInfo, "nFrameNum", 0)),
                    "device_timestamp": (
                        int(getattr(stFrameInfo, "nDevTimeStampHigh", 0)) << 32
                    ) | int(getattr(stFrameInfo, "nDevTimeStampLow", 0)),
                    "host_timestamp": int(getattr(stFrameInfo, "nHostTimeStamp", 0)),
                    "frame_exposure_time_us": float(
                        getattr(stFrameInfo, "fExposureTime", 0)
                    ),
                }

                # Extract dimensions and pixel format
                width, height, pixel_type = (
                    stFrameInfo.nWidth,
                    stFrameInfo.nHeight,
                    stFrameInfo.enPixelType,
                )

                # Handle different pixel formats
                if pixel_type == 17301513:  # BayerRG8 (color camera)
                    # Convert raw buffer to RGB image
                    raw = np.frombuffer(pData, dtype=np.uint8).reshape(height, width)
                    image = cv2.cvtColor(raw, cv2.COLOR_BAYER_RG2RGB)
                elif pixel_type == 17301505:  # Mono8 (monochrome camera)
                    # Monochrome image, no conversion needed
                    image = np.frombuffer(pData, dtype=np.uint8).reshape(height, width)
                else:
                    self.logger.warning(
                        f"Unsupported pixel format {pixel_type}. "
                        "Supported: BayerRG8 (17301513) or Mono8 (17301505)."
                    )
                    return None

                # Save to disk if requested
                if save:
                    cv2.imwrite(save_path, image)

                # Display if requested
                if display:
                    cv2.imshow("Captured Image", image)
                    cv2.waitKey(1)

                return image

            except Exception as e:
                self.logger.error(f"Image capture failed: {e}")
                self.close()
                raise

    def close(self):
        """Closes the camera safely."""
        if getattr(self, "_closed", False):
            return
        acquisition = getattr(self, "acquisition", None)
        if acquisition is not None:
            acquisition.stop()
            self.acquisition = None
        self._closed = True
        try:
            if self.cam:
                if getattr(self, "_is_grabbing", False):
                    self.cam.MV_CC_StopGrabbing()
                    self._is_grabbing = False
                    self.logger.info("Stopped grabbing")
                self.cam.MV_CC_CloseDevice()
                self.cam.MV_CC_DestroyHandle()
                self.logger.info("Camera closed and handle destroyed")
                self.cam = None
        except Exception as e:
            self.logger.error(f"Error while closing camera: {e}")
        finally:
            self._is_grabbing = False

    def __del__(self):
        """Ensure the camera is closed when the object is deleted."""
        self.close()
