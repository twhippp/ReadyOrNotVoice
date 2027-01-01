"""Menu rules for state-aware command execution.

Each action lists the command menus it is valid in and, for every key the
parser can produce, the option name (role) to select on the page the game
actually shows. Options are found by their name in the live command page, so
variants such as a locked door or a trapped door get the right key number.

Roles use the game's own command names (without the SC_ prefix). Where the game
hides a submenu-opening label as "None" on the page, a fallback key is used and
only allowed when that slot really reads "None".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

DOOR = ("DoorCommandMenu", "TrappedDoorCommandMenu")
DOOR_ANY = ("DoorCommandMenu", "TrappedDoorCommandMenu", "DoorwayCommandMenu")
NPC = ("CivilianSuspectCommandMenu",)
OFFICER = ("IndividualSwatCommandMenu",)
GROUND = ("GroundCommandMenu",)


@dataclass
class ActionSpec:
    states: tuple[str, ...]
    steps: list  # each step: role name (str) or {parser_key: role_or_None}
    variants: dict[str, list] = field(default_factory=dict)


def _spec(states, *steps, variants=None) -> ActionSpec:
    return ActionSpec(states=tuple(states), steps=list(steps), variants=variants or {})


# state -> role -> (label patterns, fallback key or None)
_DOOR_ROLES = {
    "StackUp": (("StackUp",), 1),
    "PickLock": (("PickLock",), None),
    "Open": (("Open",), 2),
    "Breach": (("Breach",), 3),
    "Scan": (("Scan",), 4),
    "Mirror": (("DeployMirrorgun",), 5),
    "Wedge": (("DeployDoorJam",), 6),
    "RemoveWedge": (("RemoveDoorJam",), None),
    "DisarmTrap": (("DisarmTrap",), None),
    "Cover": (("Cover",), 7),
    "OpenDoorClose": (("OpenDoor", "CloseDoor"), 8),
}

STATE_OPTIONS: dict[str, dict[str, tuple[tuple[str, ...], int | None]]] = {
    "DoorCommandMenu": _DOOR_ROLES,
    "TrappedDoorCommandMenu": {
        **_DOOR_ROLES,
        "Wedge": (("DeployDoorJam",), 7),
        "Cover": (("Cover",), 8),
        "OpenDoorClose": (("OpenDoor", "CloseDoor"), 9),
    },
    "DoorwayCommandMenu": {
        "StackUp": (("StackUp",), 1),
        "Open": (("Open", "Move"), 2),
        "Scan": (("Scan",), 4),
        "Cover": (("Cover",), 5),
    },
    "DoorOpenSubmenu": {
        "Clear": (("*Clear",), 1),
        "ClearFlashbang": (("*ClearFlashbang",), 2),
        "ClearStinger": (("*ClearStinger",), 3),
        "ClearCSGas": (("*ClearCSGas",), 4),
        "Clear9Bang": (("*Clear9Bang",), 5),
        "ClearLauncher": (("*ClearLauncher",), 6),
        "ClearLeader": (("*ClearLeader",), 7),
    },
    "SharedFormationSubmenu": {
        "Split": (("StackUpSplit",), 1),
        "Left": (("StackUpLeft",), 2),
        "Right": (("StackUpRight",), 3),
        "Auto": (("StackUp",), 4),
        "SingleFile": (("FallIn_Snake",), 1),
        "DoubleFile": (("FallIn_HalfSnake",), 2),
        "Diamond": (("FallIn_Diamond",), 3),
        "WedgeFormation": (("FallIn_Flock",), 4),
    },
    "SharedBreachLikeSubmenu": {
        "BreachKick": (("Kick",), 1),
        "BreachShotgun": (("Shotgun",), 2),
        "BreachC2": (("C2", "C4"), 3),
        "BreachRAM": (("RAM",), 4),
        "BreachLeader": (("Leader",), 5),
        "Clear": (("*Clear",), 1),
        "ClearFlashbang": (("*ClearFlashbang",), 2),
        "ClearStinger": (("*ClearStinger",), 3),
        "ClearCSGas": (("*ClearCSGas",), 4),
        "Clear9Bang": (("*Clear9Bang",), 5),
        "ClearLauncher": (("*ClearLauncher",), 6),
        "ClearLeader": (("*ClearLeader",), 7),
    },
    "DoorScanSubmenu": {
        "Slide": (("Slide",), 1),
        "Pie": (("Slice", "Pie"), 2),
        "Peek": (("Snap", "Peek"), 3),
    },
    "GroundCommandMenu": {
        "MoveTo": (("MoveTo",), 1),
        "FallIn": (("FallIn",), 2),
        "Cover": (("Cover",), 3),
        "Hold": (("Hold", "Resume"), 4),
        "Deploy": (("Deploy",), 5),
        "SearchArea": (("SearchAndSecureRoom", "SearchAndSecure"), 6),
    },
    "GroundDeploySubmenu": {
        "DeployFlashbang": (("DeployFlashbang",), 1),
        "DeployStinger": (("DeployStinger",), 2),
        "DeployCSGas": (("DeployCSGas",), 3),
        "Deploy9Bang": (("Deploy9Bang",), 4),
        "DeployChemlight": (("DeployChemlight",), 5),
        "DeployShield": (("DeployShield",), 6),
    },
    "CivilianSuspectCommandMenu": {
        "Restrain": (("DoArrestTarget",), 1),
        "NpcMove": (("Move",), 2),
        "NpcDeploy": (("Deploy",), 3),
        "NpcTurnAround": (("TurnAround_Individual", "TurnAround"), 4),
        "NpcMoveToExit": (("MoveTo_Exit_Individual", "MoveToExit"), 5),
    },
    "CivilianSuspectMoveSubmenu": {
        "NpcMoveHere": (("MoveTo_Individual",), 1),
        "NpcMoveMyPos": (("MoveTo_MyPosition_Individual",), 2),
        "NpcMoveStop": (("MoveTo_Stop_Individual",), 3),
    },
    "IndividualSwatCommandMenu": {
        "OfficerMove": (("Move",), 1),
        "OfficerFocus": (("Focus",), 2),
        "OfficerSwap": (("SwapWith",), 3),
        "OfficerSearchRoom": (("SearchAndSecureRoom_Individual",), 4),
        "OfficerShield": (("DeployShield", "HolsterShield"), None),
    },
    "IndividualSwatMoveSubmenu": {
        "OfficerMoveHere": (("MoveTo_Individual",), 1),
        "OfficerMoveBack": (("MoveToAndBack_Individual",), 2),
    },
    "IndividualSwatFocusSubmenu": {
        "FocusHere": (("Focus_Individual",), 1),
        "FocusMyPosition": (("Focus_MyPosition_Individual",), 2),
        "FocusDoor": (("FocusDoor_Individual",), 3),
        "FocusTarget": (("FocusTarget_Individual",), 4),
        "Unfocus": (("UnFocus_Individual",), 5),
    },
    "IndividualSwatSwapWithSubmenu": {
        "SwapAlpha": (("SwapWithAlpha*",), 1),
        "SwapBravo": (("SwapWithBeta*", "SwapWithBravo*"), 3),
        "SwapCharlie": (("SwapWithCharlie*",), 2),
        "SwapDelta": (("SwapWithDelta*",), 4),
    },
}

_CLEAR = {"1": "Clear", "2": "ClearFlashbang", "3": "ClearStinger", "4": "ClearCSGas",
          "5": "Clear9Bang", "6": "ClearLauncher", "7": "ClearLeader"}
_BREACH = {"1": "BreachKick", "2": "BreachShotgun", "3": "BreachC2", "4": "BreachRAM",
           "5": "BreachLeader"}
_GROUND_DEPLOY = {"1": "DeployFlashbang", "2": "DeployStinger", "3": "DeployCSGas",
                  "4": "Deploy9Bang", "5": "DeployChemlight", "6": "DeployShield"}
_STACK_SIDE = {"1": "Split", "2": "Left", "3": "Right", "4": "Auto"}
_FALL_IN = {"1": "SingleFile", "2": "DoubleFile", "3": "Diamond", "4": "WedgeFormation"}
_SCAN = {"1": "Slide", "2": "Pie", "3": "Peek"}
_FOCUS = {"1": "FocusHere", "2": "FocusMyPosition", "3": "FocusDoor",
          "4": "FocusTarget", "5": "Unfocus"}
_SWAP = {"1": "SwapAlpha", "2": "SwapCharlie", "3": "SwapBravo", "4": "SwapDelta"}
_NPC_DEPLOY_KEYS = {"1": None, "2": None, "3": None, "4": None, "5": None}

ACTION_SPECS: dict[str, ActionSpec] = {
    # Suspect or civilian
    "Restrain": _spec(NPC, "Restrain"),
    "Turn around": _spec(NPC, "NpcTurnAround"),
    "Move to exit": _spec(NPC, "NpcMoveToExit"),
    "NPC move here": _spec(NPC, "NpcMove", "NpcMoveHere"),
    "NPC move to me": _spec(NPC, "NpcMove", "NpcMoveMyPos"),
    "NPC stop moving": _spec(NPC, "NpcMove", "NpcMoveStop"),
    "NPC Taser": _spec(NPC, "NpcDeploy", _NPC_DEPLOY_KEYS),
    "NPC Pepper spray": _spec(NPC, "NpcDeploy", _NPC_DEPLOY_KEYS),
    "NPC Pepper ball": _spec(NPC, "NpcDeploy", _NPC_DEPLOY_KEYS),
    "NPC Beanbag": _spec(NPC, "NpcDeploy", _NPC_DEPLOY_KEYS),
    "NPC Melee": _spec(NPC, "NpcDeploy", _NPC_DEPLOY_KEYS),
    # Individual officer
    "Stop focusing": _spec(OFFICER, "OfficerFocus", "Unfocus"),
    "Focus my position": _spec(OFFICER, "OfficerFocus", "FocusMyPosition"),
    "Focus door": _spec(OFFICER, "OfficerFocus", "FocusDoor"),
    "Focus target": _spec(OFFICER, "OfficerFocus", "FocusTarget"),
    "Focus here": _spec(OFFICER, "OfficerFocus", "FocusHere"),
    "Swap with officer": _spec(OFFICER, "OfficerSwap", _SWAP),
    "Officer shield": _spec(OFFICER, "OfficerShield"),
    # Regroup / formation (ground menu only)
    "Fall in": _spec(GROUND, {"2": "FallIn"}, _FALL_IN),
    # Door commands
    "Disarm trap": _spec(DOOR, "DisarmTrap"),
    "Remove wedge": _spec(DOOR, "RemoveWedge"),
    "Pick lock": _spec(DOOR, "PickLock"),
    "Mirror under door": _spec(DOOR, "Mirror"),
    "Stack up": _spec(DOOR_ANY, "StackUp", _STACK_SIDE),
    "Breach and clear": _spec(DOOR, "Breach", _BREACH, _CLEAR),
    "Scan doorway": _spec(DOOR_ANY, "Scan", _SCAN),
    "Cover the door": _spec(DOOR_ANY, "Cover"),
    "Wedge door": _spec(DOOR, "Wedge"),
    "Open and clear": _spec(DOOR_ANY, "Open", _CLEAR),
    "Open or close door": _spec(DOOR, "OpenDoorClose"),
    # Ground commands
    "Deploy equipment": _spec(GROUND, "Deploy", _GROUND_DEPLOY),
    "Deploy flashbang": _spec(GROUND, "Deploy", "DeployFlashbang"),
    "Search area": _spec(GROUND, "SearchArea",
                         variants={"IndividualSwatCommandMenu": ["OfficerSearchRoom"]}),
    "Resume / hold toggle": _spec(GROUND, "Hold"),
    "Hold position": _spec(GROUND, "Hold"),
    "Cover": _spec(("GroundCommandMenu", "DoorCommandMenu",
                    "TrappedDoorCommandMenu", "DoorwayCommandMenu"), "Cover"),
    "Move to": _spec(GROUND, "MoveTo",
                     variants={
                         "CivilianSuspectCommandMenu": ["NpcMove", "NpcMoveHere"],
                         "IndividualSwatCommandMenu": ["OfficerMove", "OfficerMoveHere"],
                     }),
}

STATE_LABELS = {
    "DoorCommandMenu": "door menu",
    "TrappedDoorCommandMenu": "trapped door menu",
    "DoorwayCommandMenu": "doorway menu",
    "GroundCommandMenu": "ground menu",
    "CivilianSuspectCommandMenu": "suspect/civilian menu",
    "IndividualSwatCommandMenu": "officer menu",
    "DoorOpenSubmenu": "open/clear submenu",
    "SharedBreachLikeSubmenu": "breach submenu",
    "SharedFormationSubmenu": "formation submenu",
    "DoorScanSubmenu": "scan submenu",
    "GroundDeploySubmenu": "deploy submenu",
    "ThroughOpeningCommandMenu": "through-opening menu",
    "BlankMenu": "blank menu",
    "InteractionPrompt": "interaction prompt",
    "EscapeMenu": "pause menu",
}


class OptionUnavailable(Exception):
    """The selected menu page does not offer the wanted option."""


def resolve_option_key(role: str, state: str, commands: list[str]) -> str:
    """Return the number key that selects `role` on the current command page."""
    table = STATE_OPTIONS.get(state)
    if table is None or role not in table:
        raise OptionUnavailable(
            f"'{role}' is not supported by the {STATE_LABELS.get(state, state)} rule")
    patterns, fallback = table[role]
    for index, label in enumerate(commands):
        for pattern in patterns:
            regex = re.escape(pattern).replace(r"\*", ".*")
            if re.fullmatch(regex, label, re.IGNORECASE):
                return str(index + 1)
    # On a locked door the game puts Pick Lock in the Open slot (2), so the
    # Open fallback key must not be used there. The Breach (3) and Scan (4)
    # slots keep their hidden labels on a locked door, so their fallback keys
    # stay valid. If the game does not answer, the page stays the same and the
    # executor stops with "did not respond".
    open_blocked_by_lock = role == "Open" and "PickLock" in commands
    if (fallback is not None and 1 <= fallback <= len(commands)
            and commands[fallback - 1] == "None"
            and not open_blocked_by_lock):
        return str(fallback)
    raise OptionUnavailable(
        f"the game does not offer '{role}' on this menu "
        f"(page: {', '.join(commands) if commands else 'empty'})")
