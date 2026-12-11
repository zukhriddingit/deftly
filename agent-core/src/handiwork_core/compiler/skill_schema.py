from graphlib import CycleError, TopologicalSorter

from pydantic import model_validator

from handiwork_core.contracts import Contract


def ordered_steps(steps):
    by_id = {s["step_id"]: s for s in steps}
    if len(steps) != len(by_id):
        raise ValueError("Duplicate skill step ID")
    graph = TopologicalSorter()
    for i, step in enumerate(steps):
        dependencies = step.get("depends_on") or ([steps[i - 1]["step_id"]] if i else [])
        if any(d not in by_id for d in dependencies):
            raise ValueError("Unknown skill dependency")
        graph.add(step["step_id"], *dependencies)
    try:
        return [by_id[key] for key in graph.static_order()]
    except CycleError:
        raise ValueError("Cyclic skill dependencies") from None


class Skill(Contract):
    reference = "skill.schema.json"

    @model_validator(mode="after")
    def check_dependencies(self):
        ordered_steps(self.root["steps"])
        return self
