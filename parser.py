"""Turn a spoken sentence into Ready or Not command-menu key steps.

Menu layout follows Ready or Not v1.5/v1.6:

Door menu      : 1 StackUp (1 split, 2 left, 3 right, 4 auto), 2 Open/PickLock
                 (submenu: 1 clear, 2 flashbang, 3 stinger, 4 CS gas, 5 9-bang,
                 6 launcher, 7 leader), 3 Breach (1 kick, 2 shotgun, 3 C2, 4 RAM,
                 5 leader) -> clear submenu, 4 Scan (1 slide, 2 pie, 3 peek),
                 5 Mirror, 6 Wedge/DisarmTrap, 7 Cover, 8 Open/Close door,
                 9 Open door (when a trap is known)
Ground menu    : 1 MoveTo, 2 FallIn (1 single, 2 double, 3 diamond, 4 wedge),
                 3 Cover, 4 Hold/Resume, 5 Deploy (1 flashbang, 2 stinger,
                 3 CS gas, 4 9-bang, 5 chemlight, 6 shield), 6 SearchArea
NPC menu       : 1 Restrain, 2 Move (1 here, 2 my position, 3 stop),
                 3 Deploy (1 taser, 2 pepper spray, 3 pepper ball, 4 beanbag,
                 5 melee), 4 TurnAround, 5 MoveToExit
Officer menu   : 1 Move, 2 Focus (1 here, 2 my position, 3 door, 4 target,
                 5 unfocus), 3 SwapWith (1 alpha, 2 charlie, 3 bravo, 4 delta),
                 4 SearchRoom
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class Action:
    """One complete command: a name and the menu steps that issue it."""
    name: str
    steps: list[str]


@dataclass
class Plan:
    """What the player said: optional team plus one or more actions."""
    team: str | None
    actions: list[Action] = field(default_factory=list)
    text: str = ""

    def describe(self) -> str:
        labels = {"menu": "open-menu", "yell": "yell"}
        parts = []
        for action in self.actions:
            steps = " > ".join(labels.get(s, s) for s in action.steps)
            parts.append(f"{action.name} [{steps}]" if steps else action.name)
        prefix = f"{self.team} team > " if self.team else ""
        return prefix + " then ".join(parts)


# --- Text normalisation ------------------------------------------------------

_CONTRACTIONS = [
    (r"\bcan'?t\b", "cannot"),
    (r"\bwon'?t\b", "will not"),
    (r"\bdon'?t\b", "do not"),
    (r"\bdoesn'?t\b", "does not"),
    (r"\bdidn'?t\b", "did not"),
    (r"\bisn'?t\b", "is not"),
    (r"\blet'?s\b", "let us"),
    (r"\bi'?m\b", "i am"),
    (r"\byou'?re\b", "you are"),
    (r"\bwe'?re\b", "we are"),
    (r"\bthey'?re\b", "they are"),
    (r"\bthat'?s\b", "that is"),
    (r"\bwhat'?s\b", "what is"),
    (r"\bi'?ll\b", "i will"),
    (r"\byou'?ll\b", "you will"),
    (r"\bwe'?ll\b", "we will"),
]

# Fix words that speech recognition writes in several ways, then map whole
# phrases that have a fixed in-game meaning to one marker word.
_WORD_FIXES = [
    (r"\bc[\s\-]*2\b|\bc[\s\-]*two\b|\bc[\s\-]*too\b|\bsee[\s\-]*two\b", "c2"),
    (r"\bc[\s\-]*4\b|\bc[\s\-]*four\b|\bsee[\s\-]*four\b", "c4"),
    (r"\b9[\s\-]*bang(?:er)?s?\b|\bnine[\s\-]*bang(?:er)?s?\b|\bnine[\s\-]*bangers?\b", "9bang"),
    (r"\bflash[\s\-]*bangs?\b", "flashbang"),
    (r"\block[\s\-]*pick(?:ing)?\b", "pick lock"),
    (r"\bpicking\b", "pick"),
    (r"\bpepper[\s\-]*balls?\b", "pepperball"),
    (r"\bpepper[\s\-]*spray\b", "pepperspray"),
    (r"\bbean[\s\-]*bags?\b", "beanbag"),
    (r"\bchem[\s\-]*lights?\b", "chemlight"),
    (r"\btear[\s\-]*gas\b", "teargas"),
    (r"\bc[\s\-]*s[\s\-]*gas\b|\bcs[\s\-]*gas\b|\bcs[\s\-]*guess\b", "csgas"),
    (r"\bsingle[\s\-]*file\b", "singlefile"),
    (r"\bdouble[\s\-]*file\b", "doublefile"),
    (r"\bturn[\s\-]*round\b", "turn around"),
    # Speech recognition hears "stack up" as "drain's up" / "the drain's up".
    (r"\bdrains?(?:'s)?[\s\-]+up\b", "stack up"),
]

_PHRASES = [
    # Politeness and filler that carries no order.
    (r"\b(?:go ahead and|i want you to|i need you to|can you(?: guys| two)?|"
     r"could you(?: guys| two)?|would you|will you|please|right now|real quick|"
     r"for me)\b", " "),
    (r"\b(?:focus on me|focus on my position|focus me)\b", " focus my position "),
    # "On my go / on my command" = the team waits for the player to enter first.
    (r"\b(?:on my go|on my lead|on my command|on my order|on my mark|"
     r"on my signal|follow my lead|follow me in|wait for me|"
     r"wait for my (?:go|command|lead|signal|order|mark))\b", " leader_clear "),
    # Regroup phrases become the marker "fallin".
    (r"\b(?:get behind me|fall in on me|falling in|fall in|regroup on me|"
     r"form up on me|on me)\b", " fallin "),
]

_NON_WORDS = re.compile(r"[^a-z0-9_ ]+")
_SPACES = re.compile(r"\s+")


def normalize(text: str) -> str:
    t = text.lower().replace("\u2019", "'").strip()
    for pattern, repl in _CONTRACTIONS:
        t = re.sub(pattern, repl, t)
    for pattern, repl in _WORD_FIXES:
        t = re.sub(pattern, repl, t)
    for pattern, repl in _PHRASES:
        t = re.sub(pattern, repl, t)
    t = _NON_WORDS.sub(" ", t)
    return _SPACES.sub(" ", t).strip()


def _has(text: str, pattern: str) -> bool:
    return re.search(pattern, text) is not None


def detect_team(t: str) -> str | None:
    m = re.search(r"\b(blue|red|gold|golden)\b", t)
    if m:
        return "gold" if m.group(1) == "golden" else m.group(1)
    if _has(t, r"\b(all teams|all units|all of you|everyone|everybody|whole team|"
               r"entire team|squad|you all|y all|yall)\b"):
        return "gold"
    return None


def _clear_key(t: str) -> str:
    """Option number inside the 'Open' (clear) submenu."""
    if _has(t, r"\bleader_clear\b"):
        return "7"
    if _has(t, r"\b(flashbang|flash|bang|banger)\b"):
        return "2"
    if _has(t, r"\b(stinger|sting)\b"):
        return "3"
    if _has(t, r"\b(csgas|gas|teargas)\b"):
        return "4"
    if _has(t, r"\b9bang\b"):
        return "5"
    if _has(t, r"\b(launcher|40mm|forty mil|fourty mil|grenade launcher)\b"):
        return "6"
    if _has(t, r"\bleader\b"):
        return "7"
    return "1"


_WHO = (r"(?:him|her|them|the suspect|the civilian|the guy|the hostage|"
        r"the target|this guy|that guy|this person|that person)")

_DEPLOY_VERBS = r"(?:deploy|deploying|throw|throwing|toss|tossing|drop|dropping|place|placing|put|putting)"


def _parse_clause(t: str) -> Action | None:
    # --- Player shouts at a suspect (the F / Use key, no squad menu) ---------
    if t.strip() in ("police", "police freeze", "police get down"):
        return Action("Yell for compliance", ["yell"])
    if re.fullmatch(r"(?:down on the ground|(?:on )?(?:the )?(?:ground|floor))(?: now| please)?", t.strip()):
        return Action("Yell for compliance", ["yell"])
    if _has(t, r"\b(freeze|hands up|hands where|get on (?:the|your) ground|get down|"
               r"on your knees|drop (?:it|the (?:weapon|gun|knife))|do not move|"
               r"put (?:down )?(?:the |your )?(?:gun|weapon|knife)(?: down)?|"
               r"show me your hands)\b"):
        return Action("Yell for compliance", ["yell"])

    # "Everybody come over here" is a team MoveTo order, not an order to a suspect.
    if (_has(t, r"\b(blue|red|gold|golden|everyone|everybody|squad|you all|all of you|guys|"
                   r"y all|yall)\b")
            and _has(t, r"\b(come|get|move|moved|moving|gather|group)\b[^.]*"
                       r"\b(here|there|to me|my position|where i am)\b")
            and not _has(t, r"\b(him|her|them|the suspect|the civilian|guy|hostage)\b")
            and not _has(t, r"\b(fallin|regroup|formation|behind me|on me)\b")
            and not _has(t, r"\b(clear|open|breach|stack|cover|mirror|scan|hold|search|"
                            r"restrain|exit)\b")):
        return Action("Move to", ["menu", "1"])

    # --- Surrendered suspect or civilian (NPC menu) --------------------------
    if _has(t, r"\b(restrain|cuff|cuffs|handcuff|handcuffs|arrest|apprehend|detain|"
               r"zip ?tie|zip ?ties|tie (?:him|her|them) up|secure (?:him|her|them))\b"):
        return Action("Restrain", ["menu", "1"])

    if _has(t, r"\b(turn around|turn away|face (?:the )?(?:wall|away)|"
               r"turn (?:him|her|them) around)\b"):
        return Action("Turn around", ["menu", "4"])

    if (_has(t, r"\b(move|send|escort|take|walk|get|evacuate|bring)\b[^.]*\b(exit|outside|out of here)\b")
            or _has(t, r"\bevacuate\b")
            or _has(t, r"\bmove to (?:the )?exit\b")
            or _has(t, r"\b(?:get|send|move|take|walk|escort) (?:him|her|them) out\b")):
        return Action("Move to exit", ["menu", "5"])

    if _has(t, rf"\b(?:bring|move|get|send|tell|have|walk|escort|push)\s+{_WHO}\s+(?:over\s+)?(?:here|to here)\b"):
        return Action("NPC move here", ["menu", "2", "1"])
    if (_has(t, rf"\b(?:bring|move|get|send|tell|have|walk|escort|push)\s+{_WHO}\s+(?:to\s+)?(?:me|my position|where i am)\b")
            or _has(t, r"\bcome to me\b")
            or _has(t, r"\bcome (?:over )?here\b")):
        return Action("NPC move to me", ["menu", "2", "2"])
    if _has(t, r"\b(stop moving|tell (?:him|her|them) to stop|have (?:him|her|them) stop|"
               r"make (?:him|her|them) stay|tell (?:him|her|them) to stay)\b"):
        return Action("NPC stop moving", ["menu", "2", "3"])

    # Less-lethal on the person you look at.
    target_hint = (_has(t, rf"\b{_WHO}\b")
                   or _has(t, r"^(?:subdue|tase|taser|pepperspray|pepperball|beanbag|melee)\b"))
    if target_hint:
        for pattern, key, name in [
            (r"\b(taser|tase|x26|stun gun)\b", "1", "Taser"),
            (r"\bpepperspray\b", "2", "Pepper spray"),
            (r"\bpepperball\b", "3", "Pepper ball"),
            (r"\b(beanbag|less lethal shotgun)\b", "4", "Beanbag"),
            (r"\b(melee|baton|nightstick|subdue)\b", "5", "Melee"),
        ]:
            if _has(t, pattern):
                return Action(f"NPC {name}", ["menu", "3", key])

    # --- Individual officer (officer menu) -----------------------------------
    if _has(t, r"\b(stop focusing|stop focus|unfocus|defocus|release focus)\b"):
        return Action("Stop focusing", ["menu", "2", "5"])
    if _has(t, r"\bfocus(?:ing)?\b"):
        if _has(t, r"\b(my position|me|where i am)\b"):
            return Action("Focus my position", ["menu", "2", "2"])
        if _has(t, r"\b(door|doorway)\b"):
            return Action("Focus door", ["menu", "2", "3"])
        if _has(t, r"\b(target|suspect|guy|person|civilian|enemy|guy)\b"):
            return Action("Focus target", ["menu", "2", "4"])
        return Action("Focus here", ["menu", "2", "1"])
    if _has(t, r"\b(swap|switch|trade)\b") and _has(t, r"\b(alpha|alfa|bravo|charlie|delta)\b"):
        if _has(t, r"\b(alpha|alfa)\b"):
            key = "1"
        elif _has(t, r"\bcharlie\b"):
            key = "2"
        elif _has(t, r"\bbravo\b"):
            key = "3"
        else:
            key = "4"
        return Action("Swap with officer", ["menu", "3", key])

    # --- Regroup / formation (ground menu) -----------------------------------
    if (_has(t, r"\b(fallin|formation|regroup|form up|group up|rally|follow me|"
               r"behind me|stay (?:on|with) me|singlefile|doublefile|diamond)\b")
            or _has(t, r"\bwedge formation\b")):
        if _has(t, r"\b(singlefile|single|line)\b"):
            key = "1"
        elif _has(t, r"\b(doublefile|double|two by two|two)\b"):
            key = "2"
        elif _has(t, r"\bdiamond\b"):
            key = "3"
        elif _has(t, r"\bwedge\b"):
            key = "4"
        else:
            key = "1"
        return Action("Fall in", ["menu", "2", key])

    # --- Door commands -------------------------------------------------------
    if _has(t, r"\b(disarm|defuse|diffuse)\b") and _has(t, r"\b(trap|bomb|wire|tripwire|door|it)\b"):
        return Action("Disarm trap", ["menu", "6"])
    if _has(t, r"\b(remove|cut) (?:the )?(trap|wire|tripwire)\b") or t.strip() == "trap":
        return Action("Disarm trap", ["menu", "6"])
    if _has(t, r"\b(check|look|watch|search)\b[^.]*\btraps?\b"):
        return Action("Disarm trap", ["menu", "6"])
    if _has(t, r"\b(remove|unblock|unjam|unwedge|pull|take)\b[^.]*\b(wedge|jam|block)\b"):
        return Action("Remove wedge", ["menu", "6"])
    if (_has(t, r"\b(pick|pick lock)\b") and _has(t, r"\b(lock|door|it)\b")) or _has(t, r"\bpick lock\b"):
        return Action("Pick lock", ["menu", "2"])
    if (_has(t, r"\b(mirror|optiwand|wand)\b")
            or _has(t, r"\b(look|check|peek) under (?:the |that )?door\b")
            or _has(t, r"\bunder (?:the |that )?door\b")):
        return Action("Mirror under door", ["menu", "5"])
    if _has(t, r"\b(stack|stacking|line up|lineup|get on the door|"
               r"get ready on the door)\b"):
        if _has(t, r"\bleft\b"):
            key = "2"
        elif _has(t, r"\bright\b(?!\s+(?:here|there|now))"):
            key = "3"
        elif _has(t, r"\bsplit\b"):
            key = "1"
        else:
            key = "4"
        return Action("Stack up", ["menu", "1", key])

    breach_tools = r"\b(kick|shotgun|shotty|c2|c4|charge|charges|explosive|explosives|ram|battering|boom|blow)\b"
    if (_has(t, r"\b(breach|breaching|breech|breeching|break)\b")
            or (_has(t, breach_tools) and _has(t, r"\b(door|doorway|clear|in|it)\b"))):
        if _has(t, r"\b(shotgun|shotty)\b"):
            tool = "2"
        elif _has(t, r"\b(c2|c4|charge|charges|explosive|explosives|boom|blow)\b"):
            tool = "3"
        elif _has(t, r"\b(ram|battering)\b"):
            tool = "4"
        elif _has(t, r"\bleader\b"):
            tool = "5"
        else:
            tool = "1"
        return Action("Breach and clear", ["menu", "3", tool, _clear_key(t)])

    if _has(t, r"\b(scan|scanning|slide|sliding|pie|pieing|peek|peeking|peaking|"
               r"snap check|slice the pie|check the corner|check the doorway)\b"):
        if _has(t, r"\b(slide|sliding|low)\b"):
            key = "1"
        elif _has(t, r"\b(peek|peeking|peaking|quick peek|snap check|check the corner)\b"):
            key = "3"
        else:
            key = "2"
        return Action("Scan doorway", ["menu", "4", key])

    if _has(t, r"\b(cover|watch|guard)\b[^.]*\b(door|doorway)\b"):
        return Action("Cover the door", ["menu", "7"])

    if _has(t, r"\b(wedge|jam|block|chock)\b") and not _has(
            t, r"\b(formation|fallin|singlefile|doublefile|diamond|regroup)\b"):
        return Action("Wedge door", ["menu", "6"])

    clear_item = _has(t, r"\b(flashbang|flash|bangs?|bangers?|stinger|sting|csgas|teargas|"
                        r"9bang|launcher|40mm|forty mil|fourty mil)\b")
    # "gas" is also a normal word ("move up to the gas station"), so use it as
    # a clear item only when the clause also has a door or clear word.
    if (not clear_item and _has(t, r"\bgas\b")
            and _has(t, r"\b(open|opening|clear|clearing|move in|moving in|"
                       r"door|doorway|it)\b")):
        clear_item = True
    deploy_verb = _has(t, rf"\b{_DEPLOY_VERBS}\b")
    if (_has(t, r"\b(clear|clearing|move in|moving in|go in|going in|enter|entering)\b")
            and not _has(t, r"\b(search|sweep)\w*\s+and\s+(?:clear|clearing)\b")
            or (_has(t, r"\bmove(?: in| up)? (?:with|using)\b") and clear_item)
            or _has(t, r"\bleader_clear\b")
            or (clear_item and not deploy_verb)):
        return Action("Open and clear", ["menu", "2", _clear_key(t)])

    if (_has(t, r"\b(open|close|shut|opening|closing|shutting)\b")
            and (_has(t, r"\b(door|doorway|it)\b") or t.strip() in ("open", "close", "shut"))):
        return Action("Open or close door", ["menu", "8"])

    # Individual officer shield (officer menu, only shown when that officer has one).
    if _has(t, r"\bshield\b") and _has(t, r"\b(your|his|her|their)\b"):
        return Action("Officer shield", ["menu", "5"])

    # --- Equipment on the ground (ground menu) -------------------------------
    deploy_item = _has(t, r"\b(flashbang|stinger|sting|csgas|teargas|gas|9bang|chemlight|shield)\b")
    if deploy_item and (deploy_verb or _has(t, r"\b(chemlight|shield)\b")):
        if _has(t, r"\b(flashbang|flash)\b"):
            key = "1"
        elif _has(t, r"\b(stinger|sting)\b"):
            key = "2"
        elif _has(t, r"\b(csgas|gas|teargas)\b"):
            key = "3"
        elif _has(t, r"\b9bang\b"):
            key = "4"
        elif _has(t, r"\b(chemlight|light)\b"):
            key = "5"
        elif _has(t, r"\bshield\b"):
            key = "6"
        else:
            key = "1"
        return Action("Deploy equipment", ["menu", "5", key])
    if _has(t, r"\bdeploy\b"):
        return Action("Deploy flashbang", ["menu", "5", "1"])

    # --- Remaining ground commands -------------------------------------------
    # Evidence: the ground menu's Search and Secure Room order also collects
    # evidence. Catch evidence phrases before the plain Cover order.
    if _has(t, r"\b(collect|collecting|secure|securing|grab|grabbing|pick up|picking up|retrieve|"
               r"recover|bag|tag|process|cover up|find|finding|look for|looking for)\b[^.]*\bevidence\b"):
        return Action("Search area", ["menu", "6"])
    if _has(t, r"\b(search|searching|sweep|sweeping|secure (?:the|this|that) (?:area|room|building|floor)|"
               r"collect evidence|find evidence|look for evidence|clear the rest)\b"):
        return Action("Search area", ["menu", "6"])

    if _has(t, r"\b(resume|keep moving|continue moving|carry on|move again)\b"):
        return Action("Resume / hold toggle", ["menu", "4"])
    if (_has(t, r"\b(hold position|hold your position|hold here|hold there|hold up|"
                  r"hold it|hold|stay here|stay there|stay put|wait here|wait there|"
                  r"halt|stop there|stop here|remain here)\b")
            and not _has(t, r"\b(hold (?:your )?fire|hold on|hang on|"
                            r"wait a (?:second|sec|minute|moment))\b")):
        return Action("Hold position", ["menu", "4"])
    if t.strip() in ("stop", "stay", "wait", "hold", "remain", "halt"):
        return Action("Hold position", ["menu", "4"])

    # "Move there and cover me" is a MoveTo order, so check it before Cover.
    if _has(t, r"\b(move|moving|advance|push|head|go|get|walk)\b[^.]*\b"
               r"(here|there|up|over|forward|position|spot|location|point)\b"):
        return Action("Move to", ["menu", "1"])

    if _has(t, r"\b(cover|watch|guard)\b"):
        return Action("Cover", ["menu", "3"])

    if t.strip() in ("move", "moving", "advance"):
        return Action("Move to", ["menu", "1"])

    return None


def parse(text: str) -> Plan | None:
    """Parse a spoken sentence. Returns None when nothing matches a command."""
    t = normalize(text)
    if not t:
        return None

    team = detect_team(t)
    clauses = [c.strip() for c in re.split(r"\bthen\b|\bafter that\b|\bafterwards\b", t) if c.strip()]
    actions: list[Action] = []
    for clause in clauses:
        action = _parse_clause(clause)
        if action is None:
            continue
        # "Breach ... then clear it" already includes the clear step inside the
        # breach sequence, so drop the repeated clear clause.
        if (actions and action.name == "Open and clear"
                and actions[-1].name in ("Breach and clear", "Open and clear")
                and re.fullmatch(r"(?:and |then )?(?:clear|clear it|clear the room|"
                                 r"clear that room|clear the area)", clause)):
            continue
        actions.append(action)

    if not actions:
        return None
    return Plan(team=team, actions=actions, text=text)
