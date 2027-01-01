"""Read-only Ready or Not command-menu state reader (Unreal reflection).

Reads which command menu the game shows right now (for example the door menu,
the ground menu, the suspect menu, or a submenu) and the list of commands on
that page, so the voice app can check a command is possible before sending keys.
It never writes to the game process.

Signatures and the menu-page table come from the MIT-licensed VoiceReady project
(https://github.com/Samukashvili/VoiceReady); see VOICEREADY-LICENSE.txt.
"""
from __future__ import annotations

import ctypes
import fnmatch
import json
import re
import struct
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path

STATE_MAP_PATH = Path(__file__).resolve().parent / "state_map.json"

DEFAULT_LAYOUT = {
    "NamePoolBlocks": 0x10,
    "NameStride": 2,
    "ObjectClass": 0x10,
    "ObjectName": 0x18,
    "StructSuper": 0x40,
    "StructChildProperties": 0x50,
    "StructPropertiesSize": 0x58,
    "FieldClass": 0x08,
    "FieldNext": 0x18,
    "FieldName": 0x20,
    "PropertyElementSize": 0x34,
    "PropertyOffset": 0x44,
    "BoolPropertyFieldSize": 0x70,
    "BytePropertyEnum": 0x70,
    "StructPropertyStruct": 0x70,
    "EnumPropertyEnum": 0x78,
    "ArrayInner": 0x78,
    "EnumNames": 0x40,
}

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_VM_READ = 0x0010

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
psapi = ctypes.WinDLL("psapi", use_last_error=True)


class MODULEINFO(ctypes.Structure):
    _fields_ = [
        ("lpBaseOfDll", ctypes.c_void_p),
        ("SizeOfImage", wintypes.DWORD),
        ("lpEntryPoint", ctypes.c_void_p),
    ]


kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.ReadProcessMemory.argtypes = (
    wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_size_t),
)
kernel32.ReadProcessMemory.restype = wintypes.BOOL
psapi.EnumProcessModules.argtypes = (
    wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
)
psapi.EnumProcessModules.restype = wintypes.BOOL
psapi.GetModuleInformation.argtypes = (
    wintypes.HANDLE, wintypes.HMODULE, ctypes.POINTER(MODULEINFO), wintypes.DWORD,
)
psapi.GetModuleInformation.restype = wintypes.BOOL
psapi.GetModuleBaseNameW.argtypes = (
    wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD,
)
psapi.GetModuleBaseNameW.restype = wintypes.DWORD


class StateUnavailable(Exception):
    """The state source no longer matches the game (for example after a game update)."""


class ProcessMemory:
    """Read-only access to one process and its main module."""

    def __init__(self, pid: int):
        self.pid = pid
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, pid)
        if not handle:
            raise StateUnavailable(
                f"Could not open game process {pid} for reading "
                f"(Windows error {ctypes.get_last_error()}).")
        self.handle = handle
        self.main_base = 0
        self.main_size = 0
        self.main_name = ""
        self._image: bytes | None = None
        self._find_main_module()

    def _find_main_module(self) -> None:
        modules = (wintypes.HMODULE * 1024)()
        needed = wintypes.DWORD()
        if not psapi.EnumProcessModules(self.handle, modules, ctypes.sizeof(modules),
                                        ctypes.byref(needed)):
            raise StateUnavailable("Could not list game modules.")
        count = min(needed.value // ctypes.sizeof(wintypes.HMODULE), 1024)
        for i in range(count):
            info = MODULEINFO()
            if not psapi.GetModuleInformation(self.handle, modules[i], ctypes.byref(info),
                                              ctypes.sizeof(info)):
                continue
            name_buf = ctypes.create_unicode_buffer(260)
            psapi.GetModuleBaseNameW(self.handle, modules[i], name_buf, 260)
            if i == 0:
                self.main_base = int(info.lpBaseOfDll or 0)
                self.main_size = int(info.SizeOfImage)
                self.main_name = name_buf.value
                if self.main_base and self.main_size:
                    return
        raise StateUnavailable("Could not find the main game module.")

    def read_bytes(self, address: int, size: int) -> bytes | None:
        if not address or size <= 0:
            return None
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t(0)
        ok = kernel32.ReadProcessMemory(
            self.handle, ctypes.c_void_p(address), buf, ctypes.c_size_t(size),
            ctypes.byref(got))
        if not ok or got.value != size:
            return None
        return buf.raw

    def read_u32(self, address: int) -> int | None:
        raw = self.read_bytes(address, 4)
        return struct.unpack("<I", raw)[0] if raw else None

    def read_i32(self, address: int) -> int | None:
        raw = self.read_bytes(address, 4)
        return struct.unpack("<i", raw)[0] if raw else None

    def read_ptr(self, address: int) -> int:
        raw = self.read_bytes(address, 8)
        return struct.unpack("<Q", raw)[0] if raw else 0

    def module_image(self) -> bytes:
        """A snapshot of the main module, read once for signature scanning."""
        if self._image is None:
            chunk = 1024 * 1024
            parts = []
            for offset in range(0, self.main_size, chunk):
                size = min(chunk, self.main_size - offset)
                data = self.read_bytes(self.main_base + offset, size)
                parts.append(data if data is not None else bytes(size))
            self._image = b"".join(parts)
        return self._image

    def close(self) -> None:
        if getattr(self, "handle", None):
            kernel32.CloseHandle(self.handle)
            self.handle = None


def _find_pid(pattern: str):
    import psutil
    pat = pattern.lower()
    for proc in psutil.process_iter(["pid", "name"]):
        name = (proc.info.get("name") or "").lower()
        if "crash" in name:
            continue
        if fnmatch.fnmatch(name, pat):
            return proc.info["pid"]
    return None


def _pattern_regex(pattern_text: str) -> re.Pattern[bytes]:
    out = bytearray()
    for token in pattern_text.split():
        if token in ("??", "?", "*"):
            out += b"."
        else:
            out += re.escape(bytes([int(token, 16)]))
    return re.compile(bytes(out), re.DOTALL)


def _resolve_signature(memory: ProcessMemory, signature: dict) -> int:
    image = memory.module_image()
    regex = _pattern_regex(signature["pattern"])
    match = None
    for found in regex.finditer(image):
        if match is not None:
            raise StateUnavailable("A byte signature matched more than one location.")
        match = found
    if match is None:
        raise StateUnavailable("A byte signature did not match (game update?).")
    start = match.start()
    disp_at = start + int(signature["displacementOffset"])
    disp = struct.unpack_from("<i", image, disp_at)[0]
    return memory.main_base + start + int(signature["instructionEndOffset"]) + disp


class Field:
    __slots__ = ("address", "name", "type_name", "offset", "element_size")

    def __init__(self, address: int, name: str, type_name: str, offset: int,
                 element_size: int):
        self.address = address
        self.name = name
        self.type_name = type_name
        self.offset = offset
        self.element_size = element_size


class RefValue:
    __slots__ = ("address", "field", "error", "broken")

    def __init__(self, address: int = 0, field_: Field | None = None, error: str = "",
                 broken: bool = False):
        self.address = address
        self.field = field_
        self.error = error
        self.broken = broken

    @property
    def found(self) -> bool:
        return self.field is not None


class UnrealReflection:
    """Reads Unreal Engine reflection data (name pool, fields, property paths)."""

    def __init__(self, memory: ProcessMemory, name_pool: int, g_world: int,
                 layout: dict | None = None):
        self.memory = memory
        self.layout = dict(DEFAULT_LAYOUT)
        if layout:
            self.layout.update(layout)
        self.name_pool = name_pool
        self.g_world = g_world
        self._names: dict[int, str | None] = {}
        self._fields: dict[tuple[int, str], Field | None] = {}
        self._enums: dict[int, dict[int, str]] = {}

    @classmethod
    def create(cls, memory: ProcessMemory, reflection_map: dict) -> "UnrealReflection":
        name_pool = 0
        for signature in reflection_map.get("namePoolSignatures", []):
            try:
                name_pool = _resolve_signature(memory, signature)
                break
            except StateUnavailable:
                continue
        if not name_pool:
            raise StateUnavailable("No FNamePool signature matched.")
        g_world = 0
        for signature in reflection_map.get("gWorldSignatures", []):
            try:
                g_world = _resolve_signature(memory, signature)
                break
            except StateUnavailable:
                continue
        if not g_world:
            raise StateUnavailable("No GWorld signature matched.")
        reflection = cls(memory, name_pool, g_world, reflection_map.get("layout"))
        if reflection.get_name(0) != "None":
            raise StateUnavailable("FNamePool resolved, but name 0 is not 'None'.")
        world = reflection.read_ptr(g_world)
        if world:
            world_class = reflection.get_class_name(world)
            if world_class is not None and world_class != "World":
                raise StateUnavailable(
                    f"GWorld signature resolved to a {world_class}, not a World.")
        return reflection

    # --- basic reads ---------------------------------------------------------

    def read_bytes(self, address: int, size: int) -> bytes | None:
        return self.memory.read_bytes(address, size)

    def read_ptr(self, address: int) -> int:
        return self.memory.read_ptr(address)

    def read_i32(self, address: int) -> int | None:
        return self.memory.read_i32(address)

    def read_u32(self, address: int) -> int | None:
        return self.memory.read_u32(address)

    def read_bool(self, value: RefValue) -> bool | None:
        field_ = value.field
        if field_ is None:
            return None
        meta = self.read_bytes(field_.address + self.layout["BoolPropertyFieldSize"], 4)
        data = self.read_bytes(value.address + meta[1], 1) if meta else None
        if meta is None or data is None:
            return None
        return (data[0] & meta[3]) != 0

    # --- names ---------------------------------------------------------------

    def get_name(self, index: int) -> str | None:
        index &= 0xFFFFFFFF
        if index in self._names:
            return self._names[index]
        layout = self.layout
        block = index >> 16
        offset = (index & 0xFFFF) * layout["NameStride"]
        block_address = self.read_ptr(
            self.name_pool + layout["NamePoolBlocks"] + block * 8)
        name = None
        if block_address:
            header = self.read_bytes(block_address + offset, 2)
            if header:
                value = struct.unpack("<H", header)[0]
                wide = (value & 1) != 0
                length = value >> 6
                if 0 < length <= 1024:
                    raw = self.read_bytes(
                        block_address + offset + 2, length * (2 if wide else 1))
                    if raw:
                        try:
                            name = raw.decode("utf-16-le" if wide else "latin-1")
                        except UnicodeDecodeError:
                            name = None
        self._names[index] = name
        return name

    def get_object_name(self, u_object: int) -> str | None:
        index = self.read_u32(u_object + self.layout["ObjectName"])
        return None if index is None else self.get_name(index)

    def get_class(self, u_object: int) -> int:
        return self.read_ptr(u_object + self.layout["ObjectClass"])

    def get_class_name(self, u_object: int) -> str | None:
        u_class = self.get_class(u_object)
        return None if not u_class else self.get_object_name(u_class)

    # --- fields --------------------------------------------------------------

    def find_field(self, u_struct: int, name: str) -> Field | None:
        key = (u_struct, name)
        if key in self._fields:
            return self._fields[key]
        layout = self.layout
        found = None
        current = u_struct
        while current and found is None:
            prop = self.read_ptr(current + layout["StructChildProperties"])
            for _ in range(4096):
                if not prop:
                    break
                name_index = self.read_u32(prop + layout["FieldName"])
                if name_index is not None and self.get_name(name_index) == name:
                    found = self._read_field(prop, name)
                    break
                prop = self.read_ptr(prop + layout["FieldNext"])
            current = self.read_ptr(current + layout["StructSuper"])
        self._fields[key] = found
        return found

    def _read_field(self, prop: int, name: str) -> Field:
        layout = self.layout
        field_class = self.read_ptr(prop + layout["FieldClass"])
        type_index = self.read_i32(field_class) if field_class else None
        type_name = self.get_name(type_index) if type_index is not None else None
        offset = self.read_i32(prop + layout["PropertyOffset"])
        element_size = self.read_i32(prop + layout["PropertyElementSize"])
        return Field(prop, name, type_name or "",
                     -1 if offset is None else offset,
                     0 if element_size is None else element_size)

    def get_array_inner(self, array_field: Field) -> int:
        return self.read_ptr(array_field.address + self.layout["ArrayInner"])

    def get_struct_of(self, struct_property: int) -> int:
        return self.read_ptr(struct_property + self.layout["StructPropertyStruct"])

    def get_struct_size(self, u_struct: int) -> int:
        return self.read_i32(u_struct + self.layout["StructPropertiesSize"]) or 0

    def get_enum_names(self, enum_field: Field) -> dict[int, str]:
        layout = self.layout
        offset = (layout["BytePropertyEnum"] if enum_field.type_name == "ByteProperty"
                  else layout["EnumPropertyEnum"])
        u_enum = self.read_ptr(enum_field.address + offset)
        if not u_enum:
            return {}
        if u_enum in self._enums:
            return self._enums[u_enum]
        names: dict[int, str] = {}
        data = self.read_ptr(u_enum + layout["EnumNames"])
        count = self.read_i32(u_enum + layout["EnumNames"] + 8) or 0
        for index in range(min(count, 4096)):
            entry = self.read_bytes(data + index * 16, 16) if data else None
            if not entry:
                break
            name = self.get_name(struct.unpack_from("<I", entry, 0)[0])
            if name:
                short = name.rsplit("::", 1)[-1]
                names[struct.unpack_from("<q", entry, 8)[0]] = short
        self._enums[u_enum] = names
        return names

    # --- property paths ------------------------------------------------------

    def resolve_path(self, root_object: int, path: str) -> RefValue:
        current = root_object
        segments = [s.strip() for s in path.split(".") if s.strip()]
        for index, segment in enumerate(segments):
            if not current:
                return RefValue(error=f"null object before '{segment}'")
            match = re.fullmatch(r"([^\[\]]+)(?:\[(\d+)\])?", segment)
            if not match:
                return RefValue(error=f"bad path segment '{segment}'", broken=True)
            name = match.group(1)
            array_index = int(match.group(2)) if match.group(2) is not None else None
            u_class = self.get_class(current)
            field_ = self.find_field(u_class, name) if u_class else None
            if field_ is None:
                return RefValue(
                    error=f"field '{name}' not found on "
                          f"{self.get_class_name(current) or 'unknown class'}",
                    broken=True)
            value_address = current + field_.offset
            if array_index is not None:
                count = self.read_i32(value_address + 8) or 0
                if array_index >= count:
                    return RefValue(error=f"'{name}' has {count} elements")
                value_address = self.read_ptr(value_address) + array_index * 8
            if index == len(segments) - 1:
                return RefValue(address=value_address, field_=field_)
            current = self.read_ptr(value_address)
        return RefValue(error="empty path", broken=True)


# --- menu state ---------------------------------------------------------------

@dataclass
class Snapshot:
    """One read of the game's command-menu state."""
    available: bool = False
    state: str | None = None       # identified menu state name, or None
    is_open: bool | None = None    # True: menu open, False: closed, None: unknown
    commands: list[str] = field(default_factory=list)
    is_submenu: bool = False
    detail: str = ""


def _compile_token(token: str) -> re.Pattern[str]:
    alternatives = [a.strip() for a in token.split("|") if a.strip()]
    parts = [re.escape(a).replace(r"\*", ".*") for a in alternatives]
    return re.compile("^(?:" + "|".join(parts) + ")$", re.IGNORECASE)


class GameStateReader:
    """Reads the open command menu and identifies it from its command list."""

    def __init__(self, state_map: dict | None = None, process_pattern: str | None = None):
        if state_map is None:
            state_map = json.loads(STATE_MAP_PATH.read_text(encoding="utf-8"))
        self.map = state_map
        self.process_pattern = (process_pattern
                                or state_map.get("processNamePattern", "ReadyOrNot*-Win64-Shipping*"))
        self.memory: ProcessMemory | None = None
        self.reflection: UnrealReflection | None = None
        self.error = ""
        self._page_layout: tuple | None = None
        self._rules = []
        for state in state_map.get("states", []):
            submenu = state.get("submenu")
            for page in state.get("commandPages", []):
                self._rules.append((state["name"], submenu,
                                    [_compile_token(t) for t in page]))

    # --- connection ----------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self.reflection is not None

    def close(self) -> None:
        if self.memory is not None:
            self.memory.close()
        self.memory = None
        self.reflection = None

    def connect(self) -> None:
        """Attach to the running game. Raises StateUnavailable on failure."""
        self.close()
        pid = _find_pid(self.process_pattern)
        if pid is None:
            raise StateUnavailable("Ready or Not is not running.")
        memory = ProcessMemory(pid)
        try:
            reflection = UnrealReflection.create(memory, self.map["reflection"])
        except Exception:
            memory.close()
            raise
        self.memory = memory
        self.reflection = reflection
        self.error = ""

    # --- reading -------------------------------------------------------------

    def read(self) -> Snapshot:
        try:
            if self.reflection is None:
                self.connect()
            return self._read()
        except StateUnavailable as exc:
            self.close()
            self.error = str(exc)
            return Snapshot(available=False, detail=str(exc))
        except Exception as exc:  # process closed mid-read, etc.
            self.close()
            self.error = f"game state read failed: {exc}"
            return Snapshot(available=False, detail=self.error)

    def _read(self) -> Snapshot:
        reflection = self.reflection
        reflection_map = self.map["reflection"]
        world = reflection.read_ptr(reflection.g_world)
        if not world:
            return Snapshot(available=True, state=None, is_open=None, detail="no world loaded")

        escape_path = reflection_map.get("escapeMenuOpenPath", "")
        if escape_path:
            escape = reflection.resolve_path(world, escape_path)
            if escape.found and reflection.read_bool(escape) is True:
                return Snapshot(available=True, state="EscapeMenu", is_open=True,
                                detail="pause menu is open")

        menu_open_value = reflection.resolve_path(world, reflection_map["menuOpenPath"])
        if not menu_open_value.found:
            if menu_open_value.broken:
                raise StateUnavailable(
                    f"menu-open path broken: {menu_open_value.error}")
            return Snapshot(available=True, state=None, is_open=None,
                            detail=menu_open_value.error)
        is_open = reflection.read_bool(menu_open_value)
        if is_open is None:
            return Snapshot(available=True, state=None, is_open=None,
                            detail="could not read menu-open flag")
        if is_open is False:
            return Snapshot(available=True, state="GameplayNoMenu", is_open=False,
                            detail="menu closed")

        page = reflection.resolve_path(world, reflection_map["commandPagePath"])
        if not page.found:
            if page.broken:
                raise StateUnavailable(f"command-page path broken: {page.error}")
            return Snapshot(available=True, state=None, is_open=True,
                            detail=page.error)
        commands = self._read_page(page)
        if commands is None:
            raise StateUnavailable("could not read the command page entries")

        is_submenu = False
        parent_path = reflection_map.get("parentCommandsPath", "")
        if parent_path:
            parents = reflection.resolve_path(world, parent_path)
            if parents.found:
                is_submenu = (reflection.read_i32(parents.address + 8) or 0) > 0

        state = self._identify(commands, is_submenu)
        label = state or "unmapped page"
        detail = f"{label} [{','.join(commands)}]" + (" (submenu)" if is_submenu else "")
        return Snapshot(available=True, state=state, is_open=True, commands=commands,
                        is_submenu=is_submenu, detail=detail)

    def _read_page(self, page: RefValue) -> list[str] | None:
        field_ = page.field
        reflection = self.reflection
        if field_ is None:
            return None
        if self._page_layout is None or self._page_layout[0] != field_.address:
            inner = reflection.get_array_inner(field_)
            element_struct = reflection.get_struct_of(inner) if inner else 0
            command_field = (reflection.find_field(
                element_struct, self.map["reflection"].get("commandTypeField", "CommandType"))
                if element_struct else None)
            element_size = (reflection.get_struct_size(element_struct)
                            if element_struct else 0)
            if command_field is None or element_size <= command_field.offset:
                return None
            self._page_layout = (field_.address, element_size, command_field.offset,
                                 reflection.get_enum_names(command_field))
        _, element_size, type_offset, names = self._page_layout

        count = reflection.read_i32(page.address + 8) or 0
        if count < 0 or count > 64:
            return None
        if count == 0:
            return []
        data_address = reflection.read_ptr(page.address)
        data = reflection.read_bytes(data_address, count * element_size) if data_address else None
        if data is None:
            return None
        commands = []
        for index in range(count):
            value = data[index * element_size + type_offset]
            name = names.get(value, str(value))
            commands.append(name[3:] if name.startswith("SC_") else name)
        return commands

    def _identify(self, commands: list[str], is_submenu: bool) -> str | None:
        for name, submenu, tokens in self._rules:
            if len(commands) != len(tokens):
                continue
            if submenu is not None and submenu != is_submenu:
                continue
            if all(token.match(cmd) for token, cmd in zip(tokens, commands)):
                return name
        return None


def state_check(seconds: float = 5.0, process_pattern: str | None = None) -> int:
    """Diagnostic mode: print what the state reader sees while the game runs."""
    reader = GameStateReader(process_pattern=process_pattern)
    print("Connecting to Ready or Not and reading the command-menu state...")
    print("Start a mission, then open the command menu (middle mouse) to test.")
    deadline = time.time() + max(1.0, seconds)
    last = None
    saw_ok = False
    while time.time() < deadline:
        snap = reader.read()
        line = (f"available={snap.available} open={snap.is_open} state={snap.state} "
                f"detail={snap.detail}")
        if line != last:
            print(line)
            last = line
        if snap.available:
            saw_ok = True
        time.sleep(0.25)
    reader.close()
    if not saw_ok:
        print("\nState reader could not attach. The game may be closed, or a game update")
        print("may have changed the byte signatures (then the app falls back to fixed keys).")
        return 1
    return 0
