"""Layout plans: parse a plan TOML file and work out, against an inventory, the changes it asks for.

A plan lists roles, categories and channels. Only what it lists changes, and only the fields it lists; nothing is
ever deleted. See plans/README.md for the format.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .perms import parse_permissions, permission_names

EVERYONE = "@everyone"
# Plan names for channel types, and discord.py's ChannelType names they mean (inventory "type").
CHANNEL_TYPES = {
    "text": "text",
    "voice": "voice",
    "forum": "forum",
    "announcement": "news",
    "news": "news",
    "stage": "stage_voice",
    "stage_voice": "stage_voice",
}
TEXT_LIKE = {"text", "news", "forum"}
MAX_SLOWMODE_SECONDS = 21600
# Discord turns a text channel's name to lower case and spaces to dashes; a plan name that it would change would
# show as a difference on every run.
_TEXT_NAME_BAD = re.compile(r"[A-Z\s]")
_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


class PlanError(Exception):
    pass


@dataclass
class Overwrite:
    target: str
    allow: int
    deny: int


@dataclass
class Spec:
    kind: str  # role | category | channel
    name: str
    id: int | None = None
    rename_from: str | None = None
    fields: dict[str, Any] = field(default_factory=dict)
    overwrites: list[Overwrite] | None = None


@dataclass
class Plan:
    roles: list[Spec]
    categories: list[Spec]
    channels: list[Spec]


ROLE_KEYS = {"name", "id", "rename_from", "color", "hoist", "mentionable", "permissions"}
CATEGORY_KEYS = {"name", "id", "rename_from", "overwrites"}
CHANNEL_KEYS = {
    "name", "id", "rename_from", "type", "category", "topic", "nsfw", "slowmode", "sync_permissions", "overwrites",
}  # fmt: skip


def load_plan(path: Path) -> Plan:
    try:
        return parse_plan(tomllib.loads(path.read_text(encoding="utf-8")))
    except tomllib.TOMLDecodeError as e:
        raise PlanError(f"{path}: {e}") from e


def parse_plan(raw: dict[str, Any]) -> Plan:
    unknown = set(raw) - {"roles", "categories", "channels"}
    if unknown:
        raise PlanError(f"unknown top-level keys {sorted(unknown)}")
    return Plan(
        roles=[_parse_role(r) for r in raw.get("roles", [])],
        categories=[_parse_category(c) for c in raw.get("categories", [])],
        channels=[_parse_channel(c) for c in raw.get("channels", [])],
    )


def _common(kind: str, raw: dict[str, Any], keys: set[str]) -> Spec:
    label = f"{kind} {raw.get('name', '?')!r}"
    unknown = set(raw) - keys
    if unknown:
        raise PlanError(f"{label}: unknown keys {sorted(unknown)}")
    if not isinstance(raw.get("name"), str) or not raw["name"].strip():
        raise PlanError(f"{kind} without a name")
    spec = Spec(kind=kind, name=raw["name"], rename_from=raw.get("rename_from"))
    if "id" in raw:
        try:
            spec.id = int(str(raw["id"]))
        except ValueError as e:
            raise PlanError(f"{label}: id must be a number") from e
    if "overwrites" in raw:
        spec.overwrites = [_parse_overwrite(label, o) for o in raw["overwrites"]]
        targets = [o.target for o in spec.overwrites]
        if len(set(targets)) != len(targets):
            raise PlanError(f"{label}: an overwrite target is listed twice")
    return spec


def _perm_list(label: str, value: Any) -> int:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise PlanError(f"{label}: permissions must be a list of names")
    try:
        return parse_permissions(value)
    except ValueError as e:
        raise PlanError(f"{label}: {e}") from e


def _parse_overwrite(label: str, raw: dict[str, Any]) -> Overwrite:
    unknown = set(raw) - {"target", "allow", "deny"}
    if unknown or "target" not in raw:
        raise PlanError(f"{label}: an overwrite needs target, allow, deny (got {sorted(raw)})")
    ow = Overwrite(raw["target"], _perm_list(label, raw.get("allow", [])), _perm_list(label, raw.get("deny", [])))
    if ow.allow & ow.deny:
        both = ", ".join(permission_names(ow.allow & ow.deny))
        raise PlanError(f"{label}: overwrite for {ow.target} both allows and denies {both}")
    return ow


def _parse_role(raw: dict[str, Any]) -> Spec:
    spec = _common("role", raw, ROLE_KEYS)
    label = f"role {spec.name!r}"
    if "color" in raw:
        color = raw["color"]
        if color == "none":
            spec.fields["color"] = 0
        elif isinstance(color, str) and _COLOR.fullmatch(color):
            spec.fields["color"] = int(color[1:], 16)
        else:
            raise PlanError(f"{label}: color must be '#rrggbb' or 'none'")
    for key in ("hoist", "mentionable"):
        if key in raw:
            if not isinstance(raw[key], bool):
                raise PlanError(f"{label}: {key} must be true or false")
            spec.fields[key] = raw[key]
    if "permissions" in raw:
        spec.fields["permissions"] = _perm_list(label, raw["permissions"])
    return spec


def _parse_category(raw: dict[str, Any]) -> Spec:
    return _common("category", raw, CATEGORY_KEYS)


def _parse_channel(raw: dict[str, Any]) -> Spec:
    spec = _common("channel", raw, CHANNEL_KEYS)
    label = f"channel {spec.name!r}"
    ctype = CHANNEL_TYPES.get(raw.get("type", "text"))
    if ctype is None:
        raise PlanError(f"{label}: type must be one of {sorted(CHANNEL_TYPES)}")
    spec.fields["type"] = ctype
    if ctype in TEXT_LIKE and _TEXT_NAME_BAD.search(spec.name):
        raise PlanError(f"{label}: Discord stores {ctype} channel names in lower case without spaces")
    if "category" in raw:
        if not isinstance(raw["category"], str):
            raise PlanError(f"{label}: category must be a category name, or \"\" for none")
        spec.fields["category"] = raw["category"] or None
    if "topic" in raw:
        if ctype not in TEXT_LIKE:
            raise PlanError(f"{label}: only text, announcement and forum channels have a topic")
        spec.fields["topic"] = str(raw["topic"])
    if "nsfw" in raw:
        spec.fields["nsfw"] = bool(raw["nsfw"])
    if "slowmode" in raw:
        slow = raw["slowmode"]
        if ctype not in TEXT_LIKE:
            raise PlanError(f"{label}: only text, announcement and forum channels take slowmode here")
        if not isinstance(slow, int) or not 0 <= slow <= MAX_SLOWMODE_SECONDS:
            raise PlanError(f"{label}: slowmode is seconds, 0 to {MAX_SLOWMODE_SECONDS}")
        spec.fields["slowmode"] = slow
    if "sync_permissions" in raw:
        if raw["sync_permissions"] is not True:
            raise PlanError(f"{label}: sync_permissions can only be true (leave it out otherwise)")
        if spec.overwrites is not None:
            raise PlanError(f"{label}: sync_permissions and overwrites exclude each other")
        spec.fields["sync_permissions"] = True
    return spec


# --- diff ----------------------------------------------------------------------------------------------------------


@dataclass
class Action:
    op: str
    label: str
    ref: dict[str, Any]
    fields: dict[str, Any] = field(default_factory=dict)
    before: dict[str, Any] = field(default_factory=dict)

    def describe(self) -> str:
        if self.op.startswith("create"):
            return f"{self.op.replace('_', ' ')} {self.label}: {_fmt_fields(self.fields)}"
        if self.op == "delete_overwrite":
            return f"remove overwrite on {self.label}"
        changes = []
        for key, new in self.fields.items():
            old = self.before.get(key)
            if key in ("permissions", "allow", "deny"):
                added, removed = permission_names(new & ~(old or 0)), permission_names((old or 0) & ~new)
                changes.append(f"{key} " + " ".join([f"+{p}" for p in added] + [f"-{p}" for p in removed]))
            elif key == "overwrites":
                changes.append(f"overwrites -> {_fmt_fields({'overwrites': new}) if new else 'none'}")
            elif key == "synced_with":
                changes.append(f"(the same as category {new!r}, so the channel shows as synced)")
            else:
                changes.append(f"{key} {_fmt(key, old)} -> {_fmt(key, new)}")
        verb = "set overwrite on" if self.op == "set_overwrite" else self.op.replace("_", " ")
        return f"{verb} {self.label}: {'; '.join(changes)}"


def _fmt(key: str, value: Any) -> str:
    if key == "color":
        return f"#{value:06x}" if value else "none"
    if isinstance(value, dict):
        return value.get("name") or str(value.get("id"))
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return "none"
    return repr(value) if isinstance(value, str) else str(value)


def _fmt_fields(fields: dict[str, Any]) -> str:
    out = []
    for key, value in fields.items():
        if key in ("permissions", "allow", "deny"):
            out.append(f"{key} [{', '.join(permission_names(value))}]")
        elif key == "overwrites":
            for ow in value:
                out.append(
                    f"overwrite {ow['target']['name']} allow [{', '.join(permission_names(ow['allow']))}]"
                    f" deny [{', '.join(permission_names(ow['deny']))}]"
                )
        elif key == "synced_with":
            out.append(f"(overwrites copied from category {value!r}, so the channel shows as synced)")
        else:
            out.append(f"{key} {_fmt(key, value)}")
    return "; ".join(out) or "defaults"


@dataclass
class Diff:
    actions: list[Action]
    errors: list[str]
    warnings: list[str]


def _find(kind: str, spec: Spec, existing: list[dict[str, Any]], errors: list[str], prefer_parent: Any = None):
    if spec.id is not None:
        hit = [e for e in existing if e["id"] == spec.id]
        if not hit:
            errors.append(f"{kind} {spec.name!r}: no {kind} with id {spec.id}")
        return hit[0] if hit else None
    for name in [n for n in (spec.rename_from, spec.name) if n]:
        hits = [e for e in existing if e["name"] == name]
        if len(hits) > 1 and prefer_parent is not None:
            hits = [e for e in hits if e.get("category_id") == prefer_parent] or hits
        if len(hits) > 1:
            errors.append(f"{kind} {name!r}: {len(hits)} {kind}s have this name; add id = \"...\" to pick one")
            return None
        if hits:
            return hits[0]
    return None


def compute_diff(plan: Plan, inventory: dict[str, Any]) -> Diff:
    actions: list[Action] = []
    errors: list[str] = []
    warnings: list[str] = []
    roles = inventory["roles"]
    everyone = next(r for r in roles if r["default"])

    # Roles, in plan order (new roles are created in that order, so the first listed ends up highest of them).
    role_refs: dict[str, dict[str, Any]] = {EVERYONE: {"role_id": everyone["id"], "name": EVERYONE}}
    for r in roles:
        if not r["default"]:
            role_refs.setdefault(r["name"], {"role_id": r["id"], "name": r["name"]})
    for spec in plan.roles:
        if spec.name == EVERYONE:
            cur = everyone
        else:
            cur = _find("role", spec, [r for r in roles if not r["default"]], errors)
        if cur is None:
            if spec.rename_from:
                warnings.append(f"role {spec.rename_from!r} to rename does not exist; {spec.name!r} gets created")
            actions.append(Action("create_role", spec.name, {"new_role": spec.name}, {"name": spec.name, **spec.fields}))
            role_refs[spec.name] = {"new_role": spec.name, "name": spec.name}
            continue
        if cur["managed"]:
            errors.append(f"role {cur['name']!r} belongs to an integration or bot; Discord does not let it be edited")
            continue
        current = {"name": cur["name"], "color": cur["color"], "hoist": cur["hoist"],
                   "mentionable": cur["mentionable"], "permissions": cur["permissions"]}  # fmt: skip
        wanted = dict(spec.fields)
        if spec.name != EVERYONE:
            wanted["name"] = spec.name
        changed = {k: v for k, v in wanted.items() if current[k] != v}
        if changed:
            actions.append(
                Action("edit_role", cur["name"], {"role_id": cur["id"], "name": cur["name"]}, changed,
                       {k: current[k] for k in changed})  # fmt: skip
            )
        role_refs[spec.name] = {"role_id": cur["id"], "name": spec.name}

    def target_ref(label: str, target: str) -> dict[str, Any] | None:
        if target.startswith("member:"):
            try:
                return {"member_id": int(target.split(":", 1)[1]), "name": target}
            except ValueError:
                pass
        if target.startswith("role:"):
            rid = target.split(":", 1)[1]
            hit = next((r for r in roles if str(r["id"]) == rid), None)
            if hit:
                return {"role_id": hit["id"], "name": hit["name"]}
        if target in role_refs:
            return role_refs[target]
        errors.append(f"{label}: overwrite target {target!r} is not a role in the server or the plan")
        return None

    def overwrite_actions(label: str, ref: dict[str, Any], spec: Spec, current: list[dict[str, Any]]) -> None:
        for ow in spec.overwrites or []:
            tref = target_ref(label, ow.target)
            if tref is None:
                continue
            key = ("role", tref["role_id"]) if "role_id" in tref else ("member", tref.get("member_id"))
            cur = next((c for c in current if (c["target_type"], c["target_id"]) == key), None)
            olabel = f"{label} for {tref['name']}"
            if ow.allow == 0 and ow.deny == 0:
                if cur is not None:
                    actions.append(Action("delete_overwrite", olabel, {**ref, "target": tref}))
                continue
            before = {"allow": cur["allow"], "deny": cur["deny"]} if cur else {"allow": 0, "deny": 0}
            wanted = {"allow": ow.allow, "deny": ow.deny}
            if before != wanted:
                actions.append(Action("set_overwrite", olabel, {**ref, "target": tref}, wanted, before))

    def new_overwrites(label: str, spec: Spec) -> list[dict[str, Any]]:
        return merge_overwrites(label, [], spec)

    def merge_overwrites(label: str, base: list[dict[str, Any]], spec: Spec) -> list[dict[str, Any]]:
        out = list(base)
        for ow in spec.overwrites or []:
            tref = target_ref(label, ow.target)
            if tref is None:
                continue
            out = [e for e in out if _target_key(e["target"]) != _target_key(tref)]
            if ow.allow or ow.deny:
                out.append({"target": tref, "allow": ow.allow, "deny": ow.deny})
        return out

    # Categories. cat_final holds each category's overwrites as they will be after the plan, for channels that the
    # plan syncs with their category: they get the same overwrites explicitly, which is what "synced" means.
    categories = inventory["categories"]
    cat_refs: dict[str, dict[str, Any]] = {}
    cat_final: dict[tuple[str, Any], list[dict[str, Any]]] = {}
    for c in categories:
        cat_refs.setdefault(c["name"], {"category_id": c["id"], "name": c["name"]})
        cat_final[("id", c["id"])] = _entries(c["overwrites"])
    changed_cats: set[int] = set()
    for spec in plan.categories:
        cur = _find("category", spec, categories, errors)
        if cur is None:
            fields: dict[str, Any] = {"name": spec.name}
            final = new_overwrites(f"category {spec.name}", spec)
            if final:
                fields["overwrites"] = final
            actions.append(Action("create_category", spec.name, {"new_category": spec.name}, fields))
            cat_refs[spec.name] = {"new_category": spec.name, "name": spec.name}
            cat_final[("new", spec.name)] = final
            continue
        ref = {"category_id": cur["id"], "name": spec.name}
        if cur["name"] != spec.name:
            actions.append(Action("edit_category", cur["name"], ref, {"name": spec.name}, {"name": cur["name"]}))
        cat_refs[spec.name] = ref
        before = len(actions)
        overwrite_actions(f"category {spec.name}", ref, spec, cur["overwrites"])
        if len(actions) > before:
            changed_cats.add(cur["id"])
        cat_final[("id", cur["id"])] = merge_overwrites(f"category {spec.name}", cat_final[("id", cur["id"])], spec)

    def final_of(cat_ref: dict[str, Any]) -> list[dict[str, Any]]:
        return cat_final[("id", cat_ref["category_id"]) if "category_id" in cat_ref else ("new", cat_ref["new_category"])]

    # Channels.
    channels = inventory["channels"]
    cat_by_id = {c["id"]: c for c in categories}
    synced_in_plan: set[int] = set()
    for spec in plan.channels:
        want_cat = spec.fields.get("category", ...)
        cat_ref = None
        if want_cat not in (None, ...):
            cat_ref = cat_refs.get(want_cat)
            if cat_ref is None:
                errors.append(f"channel {spec.name!r}: category {want_cat!r} is not in the server or the plan")
                continue
        prefer = cat_ref.get("category_id") if cat_ref else None
        if spec.id is None:
            compatible = {"text", "news"} if spec.fields["type"] in ("text", "news") else {spec.fields["type"]}
            candidates = [c for c in channels if c["type"] in compatible]
        else:
            candidates = channels
        cur = _find("channel", spec, candidates, errors, prefer_parent=prefer)
        label = f"#{spec.name}" if spec.fields["type"] in TEXT_LIKE else spec.name
        if cur is None:
            fields = {"name": spec.name, "type": spec.fields["type"]}
            if cat_ref:
                fields["category"] = cat_ref
            for key in ("topic", "nsfw", "slowmode"):
                if key in spec.fields:
                    fields[key] = spec.fields[key]
            if spec.overwrites is not None:
                fields["overwrites"] = new_overwrites(label, spec)
            elif cat_ref:
                # The API creates a channel with exactly the overwrites it is given; Discord's own client gives a
                # new channel its category's, so the plan does the same unless it lists overwrites.
                fields["overwrites"] = final_of(cat_ref)
                fields["synced_with"] = cat_ref["name"]
            actions.append(Action("create_channel", label, {"new_channel": spec.name}, fields))
            continue

        ref = {"channel_id": cur["id"], "name": spec.name}
        if cur["type"] != spec.fields["type"] and {cur["type"], spec.fields["type"]} != {"text", "news"}:
            errors.append(f"channel {cur['name']!r} is {cur['type']}; the plan says {spec.fields['type']}")
            continue
        cur_cat = cat_by_id.get(cur["category_id"])
        current = {"name": cur["name"], "type": cur["type"], "topic": cur.get("topic"), "nsfw": cur.get("nsfw"),
                   "slowmode": cur.get("slowmode")}  # fmt: skip
        wanted = {k: v for k, v in spec.fields.items() if k in ("topic", "nsfw", "slowmode", "type")}
        wanted["name"] = spec.name
        changed = {k: v for k, v in wanted.items() if current[k] != v}
        before = {k: current[k] for k in changed}
        if want_cat is not ...:
            cur_cat_name = cur_cat["name"] if cur_cat else None
            if cat_ref is None:
                same = cur["category_id"] is None
            else:
                same = cat_ref.get("category_id", -1) == cur["category_id"]
            if not same:
                changed["category"] = cat_ref
                before["category"] = {"name": cur_cat_name} if cur_cat_name else None
        if spec.fields.get("sync_permissions"):
            if want_cat is not ...:
                sync_ref = cat_ref
            else:
                sync_ref = {"category_id": cur_cat["id"], "name": cur_cat["name"]} if cur_cat else None
            if sync_ref is None:
                errors.append(f"channel {spec.name!r}: sync_permissions needs a category")
                continue
            synced_in_plan.add(cur["id"])
            final = final_of(sync_ref)
            if _overwrite_set(final) != _overwrite_set(_entries(cur["overwrites"])):
                changed["overwrites"] = final
                changed["synced_with"] = sync_ref["name"]
                before["overwrites"] = _entries(cur["overwrites"])
        if changed:
            old_label = f"#{cur['name']}" if cur["type"] in TEXT_LIKE else cur["name"]
            actions.append(Action("edit_channel", old_label, ref, changed, before))
        overwrite_actions(label, ref, spec, cur["overwrites"])

    for ch in channels:
        if ch["category_id"] in changed_cats and ch["permissions_synced"] and ch["id"] not in synced_in_plan:
            warnings.append(
                f"#{ch['name']} is synced with its category, whose overwrites the plan changes; the API does not "
                "carry that over, so add the channel with sync_permissions = true to keep it synced"
            )

    # The bot holds @everyone's permissions too, and Discord refuses an overwrite that grants or denies one the bot
    # lacks (a plan that takes create_private_threads off @everyone would then fail to deny it on a category).
    # So @everyone's edit runs last, after every action that may still need what it removes.
    actions.sort(key=lambda a: a.op == "edit_role" and a.ref.get("role_id") == everyone["id"])
    _check_bot(inventory, everyone["id"], actions, errors, warnings)
    return Diff(actions, errors, warnings)


def _target_key(tref: dict[str, Any]) -> tuple[str, Any]:
    for key in ("role_id", "new_role", "member_id"):
        if key in tref:
            return (key, tref[key])
    raise KeyError(tref)


def _entries(inventory_overwrites: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Inventory overwrites as plan overwrite entries (target refs plus allow and deny bits)."""
    out = []
    for o in inventory_overwrites:
        if o["target_type"] == "role":
            tref = {"role_id": o["target_id"], "name": o["target_name"] or f"role:{o['target_id']}"}
        else:
            tref = {"member_id": o["target_id"], "name": f"member:{o['target_id']}"}
        out.append({"target": tref, "allow": o["allow"], "deny": o["deny"]})
    return out


def _overwrite_set(entries: list[dict[str, Any]]) -> set[tuple[Any, ...]]:
    return {(*_target_key(e["target"]), e["allow"], e["deny"]) for e in entries}


def _check_bot(
    inventory: dict[str, Any], everyone_id: Any, actions: list[Action], errors: list[str], warnings: list[str]
) -> None:
    if not actions:
        return
    features = inventory["guild"].get("features")
    if features is not None and "COMMUNITY" not in features:
        for a in actions:
            if a.fields.get("type") in ("news", "forum"):
                errors.append(
                    f"{a.label}: announcement and forum channels need Community turned on "
                    "(Server Settings, Enable Community)"
                )
    bot = inventory.get("bot")
    if bot is None:
        warnings.append("the inventory has no bot member, so the bot's permissions were not checked")
        return
    have = bot["permissions"]
    admin = "administrator" in permission_names(have)
    view = parse_permissions(["view_channel"])
    hidden = [
        a for a in actions
        if a.op in ("create_category", "create_channel")
        and any(e["target"].get("role_id") == everyone_id and e["deny"] & view for e in a.fields.get("overwrites", []))
    ]
    role_ids = bot.get("role_ids")
    if hidden and role_ids is None:
        warnings.append("the inventory has no bot roles, so hidden channels were not checked")
    elif role_ids is not None:
        bot_roles = set(role_ids)
        for a in hidden:
            allowed = any(
                e["allow"] & view
                and (e["target"].get("role_id") in bot_roles or e["target"].get("member_id") == bot["id"])
                for e in a.fields.get("overwrites", [])
            )
            if not allowed and not admin:
                errors.append(
                    f"{a.label}: denies view_channel to @everyone but allows no role the bot holds; "
                    "add an overwrite for the bot's role"
                )
    needed = 0
    granted = 0
    for a in actions:
        if a.op in ("create_role", "edit_role", "set_overwrite", "delete_overwrite"):
            needed |= parse_permissions(["manage_roles"])
        if "channel" in a.op or "category" in a.op:
            needed |= parse_permissions(["manage_channels"])
        granted |= a.fields.get("permissions", 0) | a.fields.get("allow", 0) | a.fields.get("deny", 0)
        for ow in a.fields.get("overwrites", []):
            granted |= ow["allow"] | ow["deny"]
            needed |= parse_permissions(["manage_roles"])
        # Administrator does not lift this; only the owner edits roles at or above their own highest role.
        if a.op == "edit_role":
            role = next(r for r in inventory["roles"] if r["id"] == a.ref["role_id"])
            if role["position"] >= bot["top_role_position"]:
                errors.append(f"role {role['name']!r} is not below the bot's highest role; move the bot's role up")
    missing = needed & ~have
    if missing and not admin:
        errors.append(f"the bot lacks {', '.join(permission_names(missing))}")
    missing_grants = granted & ~have
    if missing_grants and not admin:
        errors.append(
            "Discord only lets the bot grant or deny permissions it has itself; it lacks "
            f"{', '.join(permission_names(missing_grants))}. Give the bot's role Administrator for the apply, "
            "then take it away."
        )
