#!/usr/bin/env python3
"""Convert a user's Skin Shortcuts v2 menus for Unity into Skin Shortcuts 3 user data.

Unity 0.22 uses Skin Shortcuts 3, which does not read v2 menus. This reads the v2 files from
userdata/addon_data/script.skinshortcuts (skin.unity-*.DATA.xml) and writes
skin.unity.userdata.json for the same folder, holding only the differences from the skin's
defaults in shortcuts/menus.xml, the way Skin Shortcuts 3 saves them.

    python3 ss2to3.py V2_FOLDER [-o skin.unity.userdata.json] [--skin SKIN_FOLDER]

Submenu files that no current main menu item uses are left out, as v2 never showed them.
"""

import argparse
import html
import json
import os
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET

SKIN_ID = "skin.unity"
MAINMENU = "mainmenu"

# v2's create_nice_name(): localized labels with a fixed labelID
V2_NICE_NAMES = {
    "3": "videos", "2": "music", "342": "movies", "20343": "tvshows", "32022": "livetv",
    "20389": "musicvideos", "10002": "pictures", "12600": "weather", "10001": "programs",
    "32032": "dvd", "10004": "settings", "32087": "radio",
}


def text(elem, tag):
    """Stripped text of a child element, '' when missing."""
    child = elem.find(tag)
    return (child.text or "").strip() if child is not None else ""


# ---------------------------------------------------------------- skin defaults (menus.xml)

def load_defaults(skin_dir):
    """Main menu items and submenu templates from the skin's shortcuts/menus.xml."""
    root = ET.parse(os.path.join(skin_dir, "shortcuts", "menus.xml")).getroot()

    def item(elem):
        return {
            "name": elem.get("name"),
            "label": text(elem, "label"),
            "icon": text(elem, "icon"),
            "actions": [(a.text or "").strip() for a in elem.findall("action")],
            "visible": text(elem, "visible"),
            "submenu": elem.get("submenu") or "",
        }

    mainmenu = next(m for m in root.findall("menu") if m.get("name") == MAINMENU)
    main = [item(i) for i in mainmenu.findall("item")]
    submenus = {s.get("name"): [item(i) for i in s.findall("item")] for s in root.findall("submenu")}
    return main, submenus


# ---------------------------------------------------------------- v2 data

def v2_label_to_v3(label):
    """A v2 stored label as Skin Shortcuts 3 writes it."""
    m = re.fullmatch(r"\$SKIN\[(\d+)\|[^]]*\]", label)
    if m:
        return "$LOCALIZE[%s]" % m.group(1)
    m = re.fullmatch(r"::LOCAL::(\d+)", label)
    if m:
        label = m.group(1)
    if label.isdigit():
        if 32000 <= int(label) < 33000:
            return "$ADDON[script.skinshortcuts %s]" % label
        return "$LOCALIZE[%s]" % label
    return label


def slugify(value):
    """v2's slugify() (without its transliteration of non-Latin text)."""
    value = html.unescape(value)
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    value = re.sub(r"[']+", "", value.lower())
    value = re.sub(r"[^-a-z0-9]+", "-", value)
    return re.sub(r"-{2,}", "-", value).strip("-")


class LabelIds:
    """v2's get_label_id(): the name a main menu item's submenu file is stored under."""

    def __init__(self):
        self.used = []

    def get(self, label, action):
        label_id = slugify(label.replace(" ", "").lower())
        label_id = V2_NICE_NAMES.get(label_id, label_id)
        addon = addon_label_id(action)
        if addon:
            label_id = addon
        if label_id in self.used:
            count = 0
            while "%s--%d" % (label_id, count) in self.used:
                count += 1
            label_id = "%s--%d" % (label_id, count)
        self.used.append(label_id)
        return label_id


def addon_label_id(action):
    if action.startswith("RunAddOn(") and "," not in action:
        return action[9:-1]
    if action.startswith("RunScript(") and "," not in action:
        return action[10:-1]
    if "plugin://" in action and "?" not in action:
        try:
            return action[15:-1].split(",")[1].replace('"', "")[9:]
        except IndexError:
            return None
    return None


class Icons:
    """v2 showed DefaultShortcut.png for icons the skin doesn't have (xbmc.skinHasImage())."""

    def __init__(self, skin_dir):
        media = os.path.join(skin_dir, "media")
        self.images = {f.lower() for f in os.listdir(media)} if os.path.isdir(media) else set()

    def resolve(self, icon):
        if not icon or "$" in icon or ":" in icon or "/" in icon or icon.lower() in self.images:
            return icon
        return "DefaultShortcut.png"


def load_v2_file(path):
    """Shortcuts of one v2 .DATA.xml file, in order."""
    items = []
    for s in ET.parse(path).getroot().findall("shortcut"):
        items.append({
            "defaultID": text(s, "defaultID"),
            "label": text(s, "label"),
            "icon": text(s, "icon"),
            "action": text(s, "action"),
            "visible": text(s, "visible"),
            "disabled": text(s, "disabled").lower() == "true",
        })
    return items


def v2_file(folder, group):
    path = os.path.join(folder, "%s-%s.DATA.xml" % (SKIN_ID, slugify(group)))
    return path if os.path.exists(path) else None


# ---------------------------------------------------------------- conversion

# v2's check_visibility(): conditions v2 added to items at build time without storing them
V2_EXACT_VISIBILITY = {
    "quit()": "System.ShowExitButton", "quit": "System.ShowExitButton",
    "powerdown()": "System.CanPowerDown", "powerdown": "System.CanPowerDown",
    "alarmclock(shutdowntimer,shutdown())":
        "!System.HasAlarm(shutdowntimer) + [System.CanPowerDown | System.CanSuspend | System.CanHibernate]",
    "cancelalarm(shutdowntimer)": "System.HasAlarm(shutdowntimer)",
    "suspend()": "System.CanSuspend", "suspend": "System.CanSuspend",
    "hibernate()": "System.CanHibernate", "hibernate": "System.CanHibernate",
    "reset()": "System.CanReboot", "reset": "System.CanReboot",
    "system.logoff": "[System.HasLoginScreen | Integer.IsGreater(System.ProfileCount,1)] + System.Loggedon",
    "mastermode": "System.HasLocks",
    "inhibitidleshutdown(true)": "System.HasShutdown +!System.IsInhibit",
    "inhibitidleshutdown(false)": "System.HasShutdown + System.IsInhibit",
    "restartapp": "[System.Platform.Windows | System.Platform.Linux] +! System.Platform.Linux.RaspberryPi",
    "activatewindow(weather)": "!String.IsEmpty(Weather.Plugin)",
    "xbmc.playdvd()": "System.HasMediaDVD", "playdvd": "System.HasMediaDVD",
}
V2_PREFIX_VISIBILITY = [
    # library nodes (v2 read these from Kodi's node files)
    ("activatewindow(videos,videodb://movies/sets", "Library.HasContent(MovieSets)"),
    ("activatewindow(videos,videodb://movies/", "Library.HasContent(Movies)"),
    ("activatewindow(videos,videodb://tvshows/", "Library.HasContent(TVShows)"),
    ("activatewindow(videos,videodb://musicvideos/", "Library.HasContent(MusicVideos)"),
    ("activatewindow(music,musicdb://", "Library.HasContent(Music)"),
    ("activatewindowandfocus(mypvr", "PVR.HasTVChannels"),
    ("playpvr", "PVR.HasTVChannels"),
    ("activatewindow(tv", "System.HasPVRAddon"),
    ("activatewindow(radio", "System.HasPVRAddon"),
    ("activatewindow(videos,movie", "Library.HasContent(Movies)"),
    ("activatewindow(videos,recentlyaddedmovies", "Library.HasContent(Movies)"),
    ("activatewindow(videos,tvshow", "Library.HasContent(TVShows)"),
    ("activatewindow(videos,recentlyaddedepisodes", "Library.HasContent(TVShows)"),
    ("activatewindow(videos,musicvideo", "Library.HasContent(MusicVideos)"),
    ("activatewindow(videos,recentlyaddedmusicvideos", "Library.HasContent(MusicVideos)"),
    ("activatewindow(eventlog", "system.getbool(eventlog.enabled)"),
]


def v2_auto_visibility(action):
    action = action.lower().replace(" ", "").replace('"', "")
    if "plugin://" in action:
        return ""
    if action in V2_EXACT_VISIBILITY:
        return V2_EXACT_VISIBILITY[action]
    for prefix, condition in V2_PREFIX_VISIBILITY:
        if action.startswith(prefix):
            return condition
    return ""


def norm_action(action):
    return re.sub(r"\s+", "", action).replace('"', "").lower()


class Names:
    """Unique names for new items, like Skin Shortcuts 3's own user-N names."""

    def __init__(self, taken):
        self.taken = set(taken)

    def new(self, hint):
        base = "user-" + (slugify(hint) or "item")
        name, n = base, 1
        while name in self.taken:
            n += 1
            name = "%s-%d" % (base, n)
        self.taken.add(name)
        return name


# Values Unity 0.21 gave default items and later changed; a v2 file still holding one carries
# the old default, not a user's choice
V2_RETIRED_DEFAULTS = {
    "movies": {"visible": "Library.HasContent(Movies)"},
    "tvshows": {"visible": "Library.HasContent(TVShows)"},
    "settings-skin": {"label": "$LOCALIZE[166]"},
}


# Default items added after 0.21: a v2 menu lacking one hasn't removed it
V3_NEW_DEFAULTS = {"movies-files", "tvshows-files"}


def diff_item(v2, default, name, position, icons):
    """The Skin Shortcuts 3 user data entry for one item: its changes against the default."""
    entry = {"name": name}
    v2 = dict(v2, icon=icons.resolve(v2["icon"]))
    label = v2_label_to_v3(v2["label"])
    actions = [v2["action"]] if v2["action"] else ["noop"]
    if default is None:
        entry.update({"label": label, "actions": [{"action": a} for a in actions], "is_new": True})
        if v2["icon"]:
            entry["icon"] = v2["icon"]
        visible = " + ".join(c for c in (v2["visible"], v2_auto_visibility(v2["action"])) if c)
        if visible:
            entry["visible"] = visible
    else:
        retired = V2_RETIRED_DEFAULTS.get(name, {})
        if label != default["label"] and label != retired.get("label"):
            entry["label"] = label
        if actions != default["actions"]:
            entry["actions"] = [{"action": a} for a in actions]
        if v2["icon"] and v2["icon"] != default["icon"]:
            entry["icon"] = v2["icon"]
        # v2 stored no visibility where it added its own at build time; the default has that
        if (v2["visible"] and v2["visible"] != default["visible"]
                and v2["visible"] != retired.get("visible")):
            entry["visible"] = v2["visible"]
    if v2["disabled"]:
        entry["disabled"] = True
    if position is not None:
        entry["position"] = position
    return entry


def convert_menu(v2_items, defaults, names, match, icons):
    """User data for one menu: matched defaults keep their names, the rest are new items."""
    unused = list(defaults)
    entries, matched = [], []
    for v2 in v2_items:
        default = match(v2, unused)
        if default is not None:
            unused.remove(default)
            name = default["name"]
        else:
            name = names.new(v2["label"] if not v2["label"].isdigit() else v2["action"])
        matched.append((v2, default, name))
    positioned = bool(defaults)
    for pos, (v2, default, name) in enumerate(matched):
        entries.append(diff_item(v2, default, name, pos if positioned else None, icons))
    data = {"items": entries}
    removed = [d["name"] for d in unused if d["name"] not in V3_NEW_DEFAULTS]
    if removed:
        data["removed"] = removed
    return data, matched


def match_main(v2, unused):
    for d in unused:
        if v2["defaultID"] and v2["defaultID"] == d["name"]:
            return d
    return None


def match_sub(v2, unused):
    key = norm_action(v2["action"])
    for d in unused:
        if d["actions"] and norm_action(d["actions"][0]) == key:
            return d
    return None


def convert(folder, skin_dir):
    main_defaults, submenu_defaults = load_defaults(skin_dir)
    all_names = [i["name"] for i in main_defaults]
    all_names += [i["name"] for items in submenu_defaults.values() for i in items]
    names = Names(all_names)
    icons = Icons(skin_dir)
    menus = {}

    main_path = v2_file(folder, MAINMENU)
    if main_path:
        v2_main = load_v2_file(main_path)
        data, matched = convert_menu(v2_main, main_defaults, names, match_main, icons)
        menus[MAINMENU] = data
    else:
        # menu never customised: v2 showed the skin's defaults, whose labels were plain string ids
        matched = []
        for d in main_defaults:
            m = re.fullmatch(r"\$LOCALIZE\[(\d+)\]", d["label"])
            v2 = {"label": m.group(1) if m else d["label"], "action": d["actions"][0]}
            matched.append((v2, d, d["name"]))

    label_ids = LabelIds()
    for v2, default, name in matched:
        group = label_ids.get(v2["label"], v2["action"])
        path = v2_file(folder, group)
        if path is None:
            continue  # submenu never customised: the skin's default applies
        template = submenu_defaults.get(default["submenu"]) if default else None
        data, _ = convert_menu(load_v2_file(path), template or [], names, match_sub, icons)
        menus["%s/%s" % (MAINMENU, name)] = data
    return {"menus": menus}


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("v2_folder", help="the script.skinshortcuts addon_data folder with the v2 files")
    parser.add_argument("-o", "--output", default="skin.unity.userdata.json")
    parser.add_argument("--skin", default=os.path.dirname(here), help="Unity 0.22 folder (default: this repository)")
    args = parser.parse_args()
    if not v2_file(args.v2_folder, MAINMENU) and not any(
            f.startswith(SKIN_ID + "-") and f.endswith(".DATA.xml") for f in os.listdir(args.v2_folder)):
        sys.exit("No Unity menus (%s-*.DATA.xml) in %s" % (SKIN_ID, args.v2_folder))
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(convert(args.v2_folder, args.skin), f, indent=2, ensure_ascii=False)
        f.write("\n")
    print("Wrote", args.output)


if __name__ == "__main__":
    main()
