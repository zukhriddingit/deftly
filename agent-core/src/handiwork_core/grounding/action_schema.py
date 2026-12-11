from handiwork_core.contracts import registry

IPC = registry().contents("https://handiwork.local/schemas/ipc.schema.json")["$defs"]


def strict_schema(**properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


STRING = {"type": ["string", "null"]}
NUMBER = {"type": ["number", "null"]}
ACTION = strict_schema(
    observation={"type": "string"},
    remaining_steps={"type": "array", "items": {"type": "string"}},
    done={"type": "boolean"},
    dismiss={"type": "boolean"},
    action={"enum": [*IPC["action"]["enum"], None]},
    label=STRING,
    ax_id={"type": ["integer", "null"]},
    x=NUMBER,
    y=NUMBER,
    text=STRING,
    key=STRING,
    modifiers={"type": "array", "items": IPC["modifiers"]["items"]},
    dx=NUMBER,
    dy=NUMBER,
    risk_level=IPC["risk_level"],
    confidence={"type": "number"},
)
EXPLANATION = strict_schema(title={"type": "string"}, body={"type": "string"}, confidence={"type": "number"})

GOAL_VERDICT = strict_schema(observation={"type": "string"}, goal_achieved={"type": "boolean"})
