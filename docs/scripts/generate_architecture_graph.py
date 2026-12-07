"""Generate one browsable architecture map from the package's Python imports.

This reads source with ast; it never imports DropLogic or initializes hardware.
"""
from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path


AREAS = {
    "hardware": ("Hardware", "#e8eff9", "Systems and device implementations", "Sistemas e implementaciones de dispositivos"),
    "advanced_drop": ("AdvancedDrop", "#e6f2ed", "Droplets, planning and execution", "Gotas, planificación y ejecución"),
    "mcp": ("MCP", "#eeeafa", "Agent tools and runtime", "Herramientas para agentes y runtime"),
    "visualization": ("Visualization", "#e8f2f5", "Live views and frame exploration", "Vistas en directo y explorador de frames"),
    "vision": ("Vision", "#fbefdf", "Image acquisition and detection", "Adquisición y detección de imágenes"),
    "shared": ("Shared utilities", "#f0f1f3", "Base system, configuration and shared services", "Sistema base, configuración y servicios comunes"),
}


def area_for(path):
    """Group existing paths for display; source files stay in their real folders."""
    parts = path.parts
    if parts[1] in {"hardware", "mcp"}:
        return parts[1], Path(*parts[:2])
    if parts[1:3] == ("utils", "advanced_drop"):
        return "advanced_drop", Path(*parts[:3])
    if parts[1:3] == ("utils", "drop_vision"):
        return "vision", Path(*parts[:3])
    if parts[1] == "visualization" or parts[1:3] == ("utils", "visualizer"):
        return "visualization", Path(*parts[:3] if parts[1] == "utils" else parts[:2])
    return "shared", Path("droplogic")


class Imports(ast.NodeVisitor):
    """Keep source location and distinguish deferred and conditional imports."""
    def __init__(self):
        self.entries = []
        self.function_depth = 0
        self.conditional_depth = 0

    def visit_FunctionDef(self, node):
        # Defaults and decorators run in the surrounding scope.
        for expression in [*node.decorator_list, *node.args.defaults, *node.args.kw_defaults]:
            if expression is not None:
                self.visit(expression)
        self.function_depth += 1
        for statement in node.body:
            self.visit(statement)
        self.function_depth -= 1

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_If(self, node):
        self.conditional_depth += 1
        self.generic_visit(node)
        self.conditional_depth -= 1

    visit_Try = visit_If
    visit_TryStar = visit_If
    visit_For = visit_If
    visit_AsyncFor = visit_If
    visit_While = visit_If
    visit_Match = visit_If

    def record(self, node, module, level=0, names=None):
        self.entries.append({
            "module": module, "level": level, "names": names,
            "line": node.lineno, "deferred": self.function_depth > 0,
            "conditional": self.conditional_depth > 0,
        })

    def visit_Import(self, node):
        for alias in node.names:
            self.record(node, alias.name)

    def visit_ImportFrom(self, node):
        self.record(node, node.module or "", node.level, [alias.name for alias in node.names])


def resolve_targets(module, is_package, entry, modules):
    package = module if is_package else module.rpartition(".")[0]
    base = entry["module"]
    if entry["level"]:
        base = importlib.util.resolve_name("." * entry["level"] + base, package)
    if entry["names"] is None:
        return [base] if base in modules else []
    targets = set()
    for name in entry["names"]:
        child = f"{base}.{name}"
        if child in modules:
            targets.add(child)
        elif base in modules:
            targets.add(base)
    return sorted(targets)


def build_graph(package_dir):
    package_dir = Path(package_dir)
    nodes = [{"id": "root", "label": "DropLogic", "kind": "root", "parent": None, "path": "droplogic"}]
    for area, (label, color, en, es) in AREAS.items():
        nodes.append({"id": "area:" + area, "label": label, "kind": "area", "parent": "root",
                      "area": area, "color": color, "description": {"en": en, "es": es}})
    folders = set()
    modules = {}
    parsed = {}
    for path in sorted(package_dir.rglob("*")):
        if "__pycache__" in path.parts or any(part.startswith(".") for part in path.relative_to(package_dir).parts):
            continue
        relative = Path("droplogic") / path.relative_to(package_dir)
        area, prefix = area_for(relative)
        parent = "area:" + area
        if area == "visualization":
            # This area spans two existing folders; keep their actual paths.
            parent = prefix.as_posix()
            if parent not in folders:
                nodes.append({"id": parent, "label": prefix.relative_to("droplogic").as_posix(),
                              "kind": "folder", "parent": "area:visualization", "area": area, "path": parent})
                folders.add(parent)
        directory = relative if path.is_dir() else relative.parent
        for length in range(len(prefix.parts) + 1, len(directory.parts) + 1):
            folder = Path(*directory.parts[:length]).as_posix()
            if folder not in folders:
                nodes.append({"id": folder, "label": Path(folder).name, "kind": "folder", "parent": parent,
                              "area": area, "path": folder})
                folders.add(folder)
            parent = folder
        if path.suffix != ".py" or not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        identifier = relative.as_posix()
        parts = list(relative.with_suffix("").parts)
        is_package = parts[-1] == "__init__"
        if is_package:
            parts.pop()
        module = ".".join(parts)
        modules[module] = identifier
        imports = Imports()
        imports.visit(tree)
        parsed[module] = (is_package, imports.entries)
        nodes.append({"id": identifier, "label": path.name, "kind": "file", "parent": parent, "area": area,
                      "path": identifier, "lines": len(source.splitlines()),
                      "symbols": [node.name for node in tree.body if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                                  and not node.name.startswith("_")]})
    # Non-code folders (such as context and models) remain visible in the hierarchy.
    edges = []
    for module, (is_package, entries) in parsed.items():
        for entry in entries:
            for target in resolve_targets(module, is_package, entry, modules):
                if target != module:
                    edges.append({"from": modules[module], "to": modules[target], "line": entry["line"],
                                  "deferred": entry["deferred"], "conditional": entry["conditional"]})
    return {"nodes": nodes, "imports": edges}


STRINGS = {
    "en": {
        "title": "Architecture map", "intro": "Explore the folders. Select a piece to see its direct Python imports.",
        "search": "Find a file or folder…", "overview": "Overview", "fit": "Fit map", "expand": "Expand folder", "collapse": "Collapse folder",
        "hint": "Scroll to zoom. Drag nodes to reshape the map; drag the background to pan. Gentle motion stays active around the initial layout.",
        "close": "Close details",
        "legend": "Grey: contains · Blue → uses · Amber → used by", "select": "Select a piece", "uses": "Uses", "usedBy": "Used by",
        "empty": "No direct internal imports.", "source": "View source", "lines": "lines", "files": "Python files", "symbols": "Public symbols",
        "deferred": "inside a function", "conditional": "conditional", "module": "at module level", "details": "Details",
        "about": "Areas group the existing source folders; no files are relocated. Dependencies are static imports, not runtime calls or references through parent.",
        "grouped": "Connections to collapsed folders are grouped. Expand them or follow a path below to inspect individual files.",
        "missing": "The interactive graph could not load. Check your connection and reload this page.",
    },
    "es": {
        "title": "Mapa de arquitectura", "intro": "Explora las carpetas. Selecciona una pieza para ver sus imports directos de Python.",
        "search": "Buscar archivo o carpeta…", "overview": "Vista general", "fit": "Ajustar mapa", "expand": "Desplegar carpeta", "collapse": "Plegar carpeta",
        "hint": "Usa la rueda para ampliar. Arrastra nodos para reorganizar el mapa y el fondo para desplazarte. El mapa mantiene un movimiento suave alrededor de su posición inicial.",
        "close": "Cerrar detalles",
        "legend": "Gris: contiene · Azul → utiliza · Ámbar → utilizado por", "select": "Selecciona una pieza", "uses": "Utiliza", "usedBy": "Utilizado por",
        "empty": "Sin imports internos directos.", "source": "Ver código", "lines": "líneas", "files": "archivos Python", "symbols": "Símbolos públicos",
        "deferred": "dentro de una función", "conditional": "condicional", "module": "a nivel de módulo", "details": "Detalles",
        "about": "Las áreas agrupan las carpetas actuales; no se reubican archivos. Las dependencias son imports estáticos, no llamadas en ejecución ni referencias mediante parent.",
        "grouped": "Las conexiones con carpetas plegadas se agrupan. Despliégalas o sigue una ruta de la lista para ver los archivos individuales.",
        "missing": "No se ha podido cargar el gráfico interactivo. Comprueba la conexión y recarga la página.",
    },
}


def generate():
    docs = Path(__file__).resolve().parents[1]
    graph = build_graph(docs.parent / "droplogic")
    template = (Path(__file__).with_name("architecture_map.html")).read_text(encoding="utf-8")
    for language, strings in STRINGS.items():
        payload = json.dumps({**graph, "text": strings, "language": language}, ensure_ascii=False).replace("<", "\\u003c")
        page = template.replace("__GRAPH_DATA__", payload).replace("__MAP_TITLE__", strings["title"])
        (docs / f"repository_structure.{language}.md").write_text(page, encoding="utf-8")
    print(f"Architecture map updated: {len(graph['nodes'])} nodes, {len(graph['imports'])} import references.")


if __name__ == "__main__":
    generate()
