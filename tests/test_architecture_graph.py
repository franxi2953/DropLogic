"""The documentation graph must preserve real package imports without loading hardware."""
import importlib.util
from pathlib import Path


SOURCE = Path(__file__).parents[1] / "docs/scripts/generate_architecture_graph.py"
spec = importlib.util.spec_from_file_location("architecture_graph", SOURCE)
graph_builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(graph_builder)


def test_relative_package_imports_and_import_locations(tmp_path):
    package = tmp_path / "droplogic"
    (package / "utils/advanced_drop").mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "utils/__init__.py").write_text("")
    (package / "utils/advanced_drop/__init__.py").write_text(
        "from .common import Droplet\n"
        "def build():\n    from . import deferred\n"
        "if False:\n    from . import optional\n"
    )
    (package / "utils/advanced_drop/common.py").write_text("class Droplet: pass\n")
    (package / "utils/advanced_drop/deferred.py").write_text("")
    (package / "utils/advanced_drop/optional.py").write_text("")
    graph = graph_builder.build_graph(package)
    nodes = {node["id"]: node for node in graph["nodes"]}
    init = "droplogic/utils/advanced_drop/__init__.py"
    assert nodes[init]["kind"] == "file"
    assert nodes[init]["parent"] == "area:advanced_drop"
    edges = {edge["to"]: edge for edge in graph["imports"] if edge["from"] == init}
    assert set(edges) == {
        "droplogic/utils/advanced_drop/common.py",
        "droplogic/utils/advanced_drop/deferred.py",
        "droplogic/utils/advanced_drop/optional.py",
    }
    assert edges["droplogic/utils/advanced_drop/deferred.py"]["deferred"]
    assert edges["droplogic/utils/advanced_drop/optional.py"]["conditional"]
    assert not edges["droplogic/utils/advanced_drop/common.py"]["deferred"]


def test_real_graph_preserves_package_facades_and_has_valid_hierarchy():
    graph = graph_builder.build_graph(SOURCE.parents[2] / "droplogic")
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert len(nodes) == len(graph["nodes"])
    assert len([node for node in graph["nodes"] if node["kind"] == "area"]) == 6
    assert all(node["parent"] in nodes for node in graph["nodes"] if node["parent"])
    for node in graph["nodes"]:
        if node["kind"] != "file":
            continue
        parent = nodes[node["parent"]]
        while parent["kind"] != "area":
            parent = nodes[parent["parent"]]
        assert parent["id"] == "area:" + node["area"], node["path"]
    assert all(edge["from"] in nodes and edge["to"] in nodes for edge in graph["imports"])
    assert any(edge["from"] == "droplogic/hardware/box_mini1.py"
               and edge["to"] == "droplogic/utils/advanced_drop/__init__.py"
               for edge in graph["imports"])
    assert not any(edge["from"] == "droplogic/base.py"
                   and edge["to"] == "droplogic/utils/advanced_drop/__init__.py"
                   for edge in graph["imports"])


def test_invalid_source_is_reported_instead_of_silently_omitted(tmp_path):
    import pytest
    package = tmp_path / "droplogic"
    package.mkdir()
    (package / "broken.py").write_text("def broken(:\n")
    with pytest.raises(SyntaxError):
        graph_builder.build_graph(package)
