"""Claude-format tool definitions for the PCB agent.

This module only describes tools. KiCad implementations are in pcb_agent_tools.py.
RAG verification is in app/verification/rag.py. ngspice tools are in ngspice_tools.py.
It performs no KiCad, ngspice, or API calls on import.

Usage:
    from pcb_tool_definitions import tools
    from pcb_agent_tools import PCBTools
    pcb = PCBTools(workspace="./projects")
    tool_registry = pcb.registry
    # Pass tools to client.messages.create(..., tools=tools).
    # On a tool_use block:
    # result = tool_registry[block.name](**block.input)
    # Return result to Claude in a matching tool_result block.

The first 12 definitions match TOOL_SCHEMAS in pcb_agent_tools.py.
verify_design, export_spice_netlist and run_ngspice run in the main process.
Coordinates: mm; rotation: degrees.
calculate_parameters target keys:
    led_resistor: vin (V), vf (V), current (A)
    voltage_divider: vin (V), vout (V), r_bottom (ohm)
    rc_lowpass: resistance (ohm), capacitance (F)

These are client tools in Anthropic format (name, description, input_schema).
"""

from app.tools.ngspice_tools import tools as _NGSPICE_TOOLS
from app.verification.rag import TOOL as _RAG_TOOL

tools = [
    {
        "name": "lookup_component",
        "description": "Search local KiCad symbol metadata and return pins, footprint and datasheet URL. Electrical suitability is not verified.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "constraints": {
                    "type": "object",
                    "properties": {
                        "library": {"type": "string"},
                        "pin_count": {"type": "integer"},
                        "footprint": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 100}
                    },
                    "required": [],
                    "additionalProperties": False
                }
            },
            "required": ["query"],
            "additionalProperties": False
        }
    },
    {
        "name": "calculate_parameters",
        "description": "Compute LED series resistance, unloaded divider values, or RC low-pass cutoff. Units: V, A, ohm, F.",
        "input_schema": {
            "type": "object",
            "properties": {
                "circuit": {"type": "string", "enum": ["led_resistor", "voltage_divider", "rc_lowpass"]},
                "targets": {"type": "object", "additionalProperties": {"type": "number"}}
            },
            "required": ["circuit", "targets"],
            "additionalProperties": False
        }
    },
    {
        "name": "create_project",
        "description": "Create a new project directory; refuses overwriting an existing directory.",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "directory": {"type": "string"}},
            "required": ["name"],
            "additionalProperties": False
        }
    },
    {
        "name": "write_schematic",
        "description": "Generate or replace a single-sheet schematic from components and explicit net endpoint lists, e.g. R1.1. Invalidate prior PCB revision.",
        "input_schema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "components": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "ref": {"type": "string"},
                            "symbol": {"type": "string"},
                            "footprint": {"type": "string"},
                            "value": {"type": "string"},
                            "sch_x": {"type": "number"},
                            "sch_y": {"type": "number"},
                            "unconnected": {"type": "array", "items": {"type": "string"}, "minItems": 0}
                        },
                        "required": ["ref", "symbol", "footprint"],
                        "additionalProperties": False
                    },
                    "minItems": 1
                },
                "connections": {
                    "type": "object",
                    "additionalProperties": {"type": "array", "items": {"type": "string"}, "minItems": 1}
                }
            },
            "required": ["project", "components", "connections"],
            "additionalProperties": False
        }
    },
    {
        "name": "run_erc",
        "description": "Run native schematic ERC and return detailed violations; exit code 5 is normal violation feedback.",
        "input_schema": {
            "type": "object",
            "properties": {"project": {"type": "string"}},
            "required": ["project"],
            "additionalProperties": False
        }
    },
    {
        "name": "build_pcb",
        "description": "Rebuild a rectangular two-layer PCB from the schematic. Preserve reference positions where possible; reset copper and zones.",
        "input_schema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "outline": {
                    "type": "object",
                    "properties": {
                        "x": {"type": "number"},
                        "y": {"type": "number"},
                        "width": {"type": "number"},
                        "height": {"type": "number"}
                    },
                    "required": ["width", "height"],
                    "additionalProperties": False
                },
                "layers": {"type": "integer", "enum": [2]},
                "rules": {
                    "type": "object",
                    "properties": {
                        "clearance": {"type": "number"},
                        "track_width": {"type": "number"},
                        "via_diameter": {"type": "number"},
                        "via_drill": {"type": "number"},
                        "edge_clearance": {"type": "number"},
                        "thickness": {"type": "number"}
                    },
                    "required": [],
                    "additionalProperties": False
                }
            },
            "required": ["project", "outline"],
            "additionalProperties": False
        }
    },
    {
        "name": "place_components",
        "description": "Place explicitly or use simple row packing. Clears existing routing and invalidates zone fills.",
        "input_schema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "constraints": {
                    "type": "object",
                    "properties": {
                        "mode": {"type": "string", "enum": ["explicit", "rows"]},
                        "margin": {"type": "number"},
                        "gap": {"type": "number"},
                        "placements": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "ref": {"type": "string"},
                                    "x": {"type": "number"},
                                    "y": {"type": "number"},
                                    "rotation": {"type": "number"},
                                    "side": {"type": "string", "enum": ["F.Cu", "B.Cu"]}
                                },
                                "required": ["ref", "x", "y"],
                                "additionalProperties": False
                            },
                            "minItems": 0
                        }
                    },
                    "required": [],
                    "additionalProperties": False
                }
            },
            "required": ["project"],
            "additionalProperties": False
        }
    },
    {
        "name": "route_pcb",
        "description": "Route with a configured local Freerouting JAR, or write explicit tracks/vias. Replaces existing routing by default, refills zones and runs DRC.",
        "input_schema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "constraints": {
                    "type": "object",
                    "properties": {
                        "mode": {"type": "string", "enum": ["freerouting", "manual"]},
                        "replace": {"type": "boolean"},
                        "jar": {"type": "string"},
                        "timeout": {"type": "number"},
                        "max_passes": {"type": "integer", "minimum": 1},
                        "tracks": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "net": {"type": "string"},
                                    "points": {
                                        "type": "array",
                                        "items": {
                                            "type": "array",
                                            "items": {"type": "number"},
                                            "minItems": 2,
                                            "maxItems": 2
                                        },
                                        "minItems": 2
                                    },
                                    "width": {"type": "number"},
                                    "layer": {"type": "string", "enum": ["F.Cu", "B.Cu"]}
                                },
                                "required": ["net", "points"],
                                "additionalProperties": False
                            },
                            "minItems": 0
                        },
                        "vias": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "net": {"type": "string"},
                                    "x": {"type": "number"},
                                    "y": {"type": "number"},
                                    "diameter": {"type": "number"},
                                    "drill": {"type": "number"}
                                },
                                "required": ["net", "x", "y"],
                                "additionalProperties": False
                            },
                            "minItems": 0
                        }
                    },
                    "required": [],
                    "additionalProperties": False
                }
            },
            "required": ["project"],
            "additionalProperties": False
        }
    },
    {
        "name": "fill_zones",
        "description": "Replace all copper zones with specified polygons and fill using KiCad. Omit zones to refill current zones.",
        "input_schema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "zones": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "net": {"type": "string"},
                            "points": {
                                "type": "array",
                                "items": {
                                    "type": "array",
                                    "items": {"type": "number"},
                                    "minItems": 2,
                                    "maxItems": 2
                                },
                                "minItems": 3
                            },
                            "layer": {"type": "string", "enum": ["F.Cu", "B.Cu"]},
                            "clearance": {"type": "number"}
                        },
                        "required": ["net", "points"],
                        "additionalProperties": False
                    },
                    "minItems": 0
                }
            },
            "required": ["project"],
            "additionalProperties": False
        }
    },
    {
        "name": "run_drc",
        "description": "Run native board DRC, including schematic parity by default. Returns violations for repair.",
        "input_schema": {
            "type": "object",
            "properties": {"project": {"type": "string"}, "check_schematic": {"type": "boolean"}},
            "required": ["project"],
            "additionalProperties": False
        }
    },
    {
        "name": "inspect_design",
        "description": "Read schematic design state and actual PCB footprint/pad coordinates and nets. Coordinates are mm.",
        "input_schema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "scope": {"type": "string", "enum": ["all", "schematic", "pcb"]}
            },
            "required": ["project"],
            "additionalProperties": False
        }
    },
    {
        "name": "export_design",
        "description": "Export previews, BOM, STEP or manufacturing files. Gerber/drill/positions require no ERC/DRC violations.",
        "input_schema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "formats": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["schematic_svg", "pcb_svg", "gerber", "drill", "bom", "positions", "step"]
                    },
                    "minItems": 1
                }
            },
            "required": ["project"],
            "additionalProperties": False
        }
    }
]

tools.extend([_RAG_TOOL, *_NGSPICE_TOOLS])

# Optional compatibility alias.
TOOL_SCHEMAS = tools
