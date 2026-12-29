"""The icon on Linux desktops that show StatusNotifierItem icons over D-Bus: KDE, Cinnamon, Xfce, and GNOME with its
AppIndicator extension. One thread, one connection: calls from the desktop are answered between two looks at the
worker's file. jeepney (pure Python, nothing below it) speaks the bus's language."""
from __future__ import annotations

import os
import time

from jeepney import DBusAddress, HeaderFields, MatchRule, MessageType, new_error, new_method_call, new_method_return, new_signal
from jeepney.bus_messages import message_bus
from jeepney.io.blocking import open_dbus_connection

from .status import ATTENTION, tooltip
from .tray import POLL, Model, menu, rgba

ITEM, MENU = "org.kde.StatusNotifierItem", "com.canonical.dbusmenu"
ITEM_PATH, MENU_PATH = "/StatusNotifierItem", "/MenuBar"
WATCHER = "org.kde.StatusNotifierWatcher"
WAIT_FOR_DESKTOP = 600          # seconds without a place for tray icons before giving up
PROPS = "org.freedesktop.DBus.Properties"
SIZES = (22, 32, 48)
IDS = {"window": 1, "web": 2, "pause": 3, "resume": 4, "start": 5, "hide": 6}    # always the same, so a click on a menu
#                                                  that changed a moment ago can't do something else; other lines: 100 up
UNKNOWN = "org.freedesktop.DBus.Error.UnknownMethod"

ITEM_XML = f"""<node><interface name="{ITEM}">
<property name="Category" type="s" access="read"/><property name="Id" type="s" access="read"/>
<property name="Title" type="s" access="read"/><property name="Status" type="s" access="read"/>
<property name="IconName" type="s" access="read"/><property name="IconPixmap" type="a(iiay)" access="read"/>
<property name="ToolTip" type="(sa(iiay)ss)" access="read"/><property name="ItemIsMenu" type="b" access="read"/>
<property name="Menu" type="o" access="read"/>
<method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="Scroll"><arg type="i" direction="in"/><arg type="s" direction="in"/></method>
<signal name="NewIcon"/><signal name="NewToolTip"/><signal name="NewTitle"/>
<signal name="NewStatus"><arg type="s"/></signal></interface></node>"""
MENU_XML = f"""<node><interface name="{MENU}">
<property name="Version" type="u" access="read"/><property name="Status" type="s" access="read"/>
<property name="TextDirection" type="s" access="read"/><property name="IconThemePath" type="as" access="read"/>
<method name="GetLayout"><arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="as" direction="in"/>
<arg type="u" direction="out"/><arg type="(ia{{sv}}av)" direction="out"/></method>
<method name="GetGroupProperties"><arg type="ai" direction="in"/><arg type="as" direction="in"/>
<arg type="a(ia{{sv}})" direction="out"/></method>
<method name="GetProperty"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="out"/></method>
<method name="Event"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="in"/>
<arg type="u" direction="in"/></method>
<method name="EventGroup"><arg type="a(isvu)" direction="in"/><arg type="ai" direction="out"/></method>
<method name="AboutToShow"><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
<method name="AboutToShowGroup"><arg type="ai" direction="in"/><arg type="ai" direction="out"/>
<arg type="ai" direction="out"/></method>
<signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal></interface></node>"""


def pixmaps(state: str) -> list:
    out = []
    for n in SIZES:
        px = rgba(state, n)
        out.append((n, n, b"".join(px[i + 3:i + 4] + px[i:i + 3] for i in range(0, len(px), 4))))   # ARGB
    return out


def numbered(items: list) -> dict:
    """{number: (what, text)}, in the menu's order."""
    return {IDS.get(what, 100 + i): (what, text) for i, (what, text) in enumerate(items)}


class Icon:
    def __init__(self, model: Model, conn):
        self.model, self.conn = model, conn
        self.name = f"{ITEM}-{os.getpid()}-1"
        self.rev, self.shown, self.on = 1, None, True
        self.v = model.look()
        self.items = numbered(menu(self.v))
        self.placed = False             # the desktop has our icon
        self.asked_for = {}             # serial of our own calls -> what they were
        model.quit = lambda: setattr(self, "on", False)

    # ---- what the desktop asks
    def props(self, iface: str) -> dict:
        if iface == MENU:
            return {"Version": ("u", 3), "Status": ("s", "normal"), "TextDirection": ("s", "ltr"),
                    "IconThemePath": ("as", [])}
        head, _, rest = tooltip(self.v, 400).partition("\n")
        return {"Category": ("s", "ApplicationStatus"), "Id": ("s", "reelsift"), "Title": ("s", "Reelsift"),
                "Status": ("s", "NeedsAttention" if self.v["state"] == ATTENTION else "Active"),
                "IconName": ("s", ""), "IconPixmap": ("a(iiay)", pixmaps(self.v["state"])),
                "AttentionIconName": ("s", ""), "AttentionIconPixmap": ("a(iiay)", pixmaps(self.v["state"])),
                "ToolTip": ("(sa(iiay)ss)", ("", [], head, _html(rest))),
                "ItemIsMenu": ("b", False), "Menu": ("o", MENU_PATH), "WindowId": ("i", 0)}

    def item(self, i: int) -> dict:
        what, text = self.items[i]
        if what == "-":
            return {"type": ("s", "separator"), "visible": ("b", True)}
        return {"label": ("s", text.replace("_", "__")), "enabled": ("b", True), "visible": ("b", True)}

    def answer(self, m) -> None:
        h = m.header.fields
        iface, member, path = h.get(HeaderFields.interface), h.get(HeaderFields.member), h.get(HeaderFields.path)
        body = m.body
        r = None                                        # (signature, body) of the answer
        do = None
        if iface == PROPS and member == "Get":
            p = self.props(body[0]).get(body[1])
            r = ("v", (p,)) if p else None
        elif iface == PROPS and member == "GetAll":
            r = ("a{sv}", (self.props(body[0]),))
        elif member == "Introspect":
            r = ("s", ({ITEM_PATH: ITEM_XML, MENU_PATH: MENU_XML}.get(path, "<node/>"),))
        elif iface == ITEM or (iface is None and path == ITEM_PATH):
            r = (None, ())
            do = "window" if member == "Activate" else None
        elif member == "GetLayout":
            kids = [] if body[0] else [("(ia{sv}av)", (i, self.item(i), [])) for i in self.items]
            top = self.item(body[0]) if body[0] in self.items else {"children-display": ("s", "submenu")}
            r = ("u(ia{sv}av)", (self.rev, (body[0], top, kids)))
        elif member == "GetGroupProperties":
            ids = body[0] or list(self.items)
            r = ("a(ia{sv})", ([(i, self.item(i)) for i in ids if i in self.items],))
        elif member == "GetProperty" and body[0] in self.items:
            r = ("v", (self.item(body[0]).get(body[1], ("s", "")),))
        elif member == "Event":
            r, do = (None, ()), self.clicked(body[0], body[1])
        elif member == "EventGroup":
            r = ("ai", ([],))
            do = next((x for x in (self.clicked(e[0], e[1]) for e in body[0]) if x), None)
        elif member == "AboutToShow":
            r = ("b", (False,))
        elif member == "AboutToShowGroup":
            r = ("aiai", ([], []))
        if not m.header.flags & 1:                      # 1: no answer wanted
            self.conn.send(new_method_return(m, *r) if r and r[0] else new_method_return(m) if r
                           else new_error(m, UNKNOWN, "s", (f"no {member}",)))
        if do:
            self.model.do(do)

    def clicked(self, i: int, event: str) -> str | None:
        what = self.items[i][0] if event == "clicked" and i in self.items else "-"
        return None if what == "-" else what or "window"

    # ---- telling the desktop
    def signal(self, path: str, iface: str, name: str, sig=None, body=()) -> None:
        self.conn.send(new_signal(DBusAddress(path, interface=iface), name, sig, body))

    def refresh(self) -> None:
        self.v = self.model.look()
        items = numbered(menu(self.v))
        if items != self.items:
            self.items, self.rev = items, self.rev + 1
            self.signal(MENU_PATH, MENU, "LayoutUpdated", "ui", (self.rev, 0))
        want = (self.v["state"], tooltip(self.v, 400))
        if want != self.shown:
            if not self.shown or want[0] != self.shown[0]:
                for n in ("NewIcon", "NewAttentionIcon"):
                    self.signal(ITEM_PATH, ITEM, n)
                self.signal(ITEM_PATH, ITEM, "NewStatus", "s", (self.props(ITEM)["Status"][1],))
            self.signal(ITEM_PATH, ITEM, "NewToolTip")
            self.shown = want

    def register(self) -> None:
        """Ask the desktop to show us. The answer comes later, in the loop: nothing here waits for one."""
        serial = next(self.conn.outgoing_serial)
        self.asked_for[serial] = "register"
        self.conn.send(new_method_call(DBusAddress("/StatusNotifierWatcher", WATCHER, WATCHER),
                                       "RegisterStatusNotifierItem", "s", (self.name,)), serial=serial)

    def loop(self) -> None:
        self.conn.send(message_bus.RequestName(self.name))
        self.conn.send(message_bus.AddMatch(MatchRule(type="signal", sender="org.freedesktop.DBus",
                                                      interface="org.freedesktop.DBus", member="NameOwnerChanged",
                                                      path="/org/freedesktop/DBus")))
        self.register()
        began = time.monotonic()
        next_look = 0.0
        while self.on:
            if time.monotonic() >= next_look:
                if self.model.leaving():
                    break
                self.refresh()
                next_look = time.monotonic() + POLL
                if not self.placed and time.monotonic() - began > WAIT_FOR_DESKTOP:
                    raise RuntimeError("this desktop has no place for tray icons")
            try:
                m = self.conn.receive(timeout=max(0.05, next_look - time.monotonic()))
            except TimeoutError:
                continue
            kind, f = m.header.message_type, m.header.fields
            if kind == MessageType.method_call:
                try:
                    self.answer(m)
                except (IndexError, KeyError, TypeError, ValueError) as e:
                    self.conn.send(new_error(m, UNKNOWN, "s", (str(e),)))
            elif kind in (MessageType.method_return, MessageType.error):
                if self.asked_for.pop(f.get(HeaderFields.reply_serial), None):
                    self.placed = kind == MessageType.method_return
            elif f.get(HeaderFields.member) == "NameOwnerChanged" and m.body[0] == WATCHER:
                self.placed, began = False, time.monotonic()
                if m.body[2]:                           # the desktop's panel started (again)
                    self.register()


def _html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br>")


def show_icon(model: Model) -> None:
    conn = open_dbus_connection(bus="SESSION")
    try:
        Icon(model, conn).loop()
    finally:
        conn.close()
