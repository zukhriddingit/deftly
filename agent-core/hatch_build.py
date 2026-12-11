"""Bundle the shared schemas into the wheel as handiwork_core/schemas (finding 33)."""

from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

SCHEMA_FILES = ("ipc.schema.json", "run.schema.json", "skill.schema.json", "mock_script.schema.json")


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        root = Path(self.root)
        # In the checkout the schemas sit beside agent-core; in an unpacked sdist, inside it.
        for base in (root.parent / "shared" / "schemas", root / "shared" / "schemas"):
            if all((base / name).is_file() for name in SCHEMA_FILES):
                break
        else:
            raise FileNotFoundError("shared/schemas not found next to or inside agent-core")
        for name in SCHEMA_FILES:
            build_data["force_include"][str(base / name)] = f"handiwork_core/schemas/{name}"
