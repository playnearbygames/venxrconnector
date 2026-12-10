"""The create contract: how every ad platform connector lets venxr create campaigns in bulk.

venxr's bulk create (backend modules/create) knows nothing about any platform. It asks the connector what can be
created, has the platform check rows before anything is real, creates level by level, and reads objects back in
the same shape for copying. A platform supports bulk create when its connector has the tools below; nothing in
the backend or the web changes per platform (plans/BULK_ANY_PLATFORM_PLAN.md). The field list comes from the
platform's own description of its API (a spec file or a field service), never from a list written in the backend.

Levels are venxr's three: "campaign", "adset" (the middle level: ad set, ad group, line item…) and "ad". One level
is one create call: a platform's own sub-objects (Google's campaign budget, Meta's creative) are made inside the
connector. Field keys are the platform's own parameter names; money is in the unit `money_unit` says, in every
tool, both ways. A key may be a dotted path into one of the platform's nested parameters ("targeting.age_min",
"creative.object_story_spec.link_data.message"): the connector builds the nested object from them when creating,
and reads it back flattened the same way.

Every tool takes the account as `account_id`, whatever the connector calls it elsewhere, so bulk create calls every
platform the same way (the read gate adds the account's other arguments: login customer, region…).

Read tools:
  creatable_fields(account_id) -> fields_result(): the levels, what each field is, and the field whose value is
      the campaign type (tabs in the sheet, and the key learned rules are filed under).
  account_limits(account_id) -> limits_result(): currency, money unit, time zone and the smallest / largest
      daily budget the platform takes on this account (None where it doesn't say).
  validate_tree(account_id, trees) -> {"results": [node_result()]}: OPTIONAL. The platform's own dry run, nothing
      created. With sheet.dry_pending_media, a media value may be "drive:<file id>" (a Drive file uploaded only when
      publishing): the connector checks the rest of the object (e.g. with media the account already has) and leaves
      out answers about that media. trees: [{"ref", "level": "campaign", "params", "children": [{"ref", "level": "adset", "params",
      "children": [...]}]}]; a node may instead name an existing parent with "parent_id". Every node gets a result;
      checked=False where the platform couldn't check it without its parent existing. strict=True: activation
      (anything that couldn't be looked up is a problem). An error may say "sev": "note" (shown, not blocking) and
      "kind": "check" (the connector's own sheet check, already worded for the person), and "allowed": [the values
      the platform said that field takes, when its refusal lists them]: bulk create remembers them per API version
      and offers them in that field's dropdown from then on.
  find_created(account_id, level, parent_id, names, since) -> {"objects": [{"id", "name", "created_time"}]}:
      objects made at or after `since` (epoch seconds) under a parent, by name: how a create whose answer was lost
      is found instead of sent again.
  browse_objects(account_id, level="campaign", parent_id=None, query=None, after=None, limit=200, status=None,
                 parent_level=None, counts=False)
      -> {"items": [{"id", "name", "status", "children": int | None, "parent_id", "created_time"?, "counts"?,
      "path"?}], "next_after": str | None}: one level at a time, newest first where the platform can say
      (created_time when it has one), for the copy picker and for which fields an account uses. `query` searches
      names and ids on the platform's side. Without a parent_id argument an ad set / ad level lists the whole
      account, and each item says its parent_id. The copy picker reads it lazily: a page of campaigns, then a
      parent's children when it's opened. Optional, where the platform can: status (the statuses to keep),
      parent_level="campaign" with level="ad" (every ad of a campaign in one read, each with its parent_id),
      counts=True (an item's "counts": {"adset": n, "ad": n} under it, so an unopened row can show them) and, on
      an ad set or ad read without a parent, "path": {"campaign": {"id", "name", "status"}, "adset": {…}} (where a
      search hit is shown).
  read_as_creatable(account_id, level, ids) -> {"objects": [creatable_object()], "errors": {id: message}}:
      objects as create would take them (the same keys and units as creatable_fields), plus "not_creatable":
      the fields read that create can't set, so a copy can say what it left out, and optionally "notes": what else
      the copy should tell the person (worded for them), shown on the copied row, and optionally "results": {key:
      value} for result columns the connector names in sheet.results (e.g. "source_creative_id": the original's
      creative, so the person can reuse it), filled on the copied row. OPTIONAL argument checking=True
      (sent only by the after-creation check): also read every setting a sheet can send that the platform can
      read, so what was sent is compared with what the platform has, never with a field that wasn't asked for.
  resolve_values(account_id, field, values) -> {"values": {value: {"ok": True, "id", "label"} | {"ok": False,
      "why"}}}: OPTIONAL. What people type for a field marked lookup=True (a city, an interest, a Page's name) ->
      the id the platform takes. Without it, those cells take ids only. An answer may add "note" (found, but not by
      that exact name: said on the cell so it's checked), for a part of a list's item, "field" (another part of
      the same item the platform files that id under, e.g. a behaviour written in an interests column), and "ids"
      when one value names several things (places written with commas, "Mumbai, Pune"): a list field takes them all.

Lists: a setting that holds a list of items with the same parts (carousel cards, attribution windows) is kind "list"
with "items": the fields of one item, keyed from the item ("link", "call_to_action.type"; a part may be a list of its
own). read_as_creatable answers it as a list of items, each {item key: value}; create_objects gets it back the same
way, and the connector nests each item as it nests dotted keys. The sheet gives every part of every item its own
numbered column ("<field>.<n>.<part>"), so nobody types JSON. "json" is left for settings whose parts the platform
doesn't describe.

Images and videos: a field marked media="image" / "video" takes the platform's id of an uploaded image or video (Meta:
an image hash, a video id). A json field may instead say media={"<key>": "image" | "video"}: wherever that key
appears inside its value (a carousel card's image_hash, a placement asset's hash), it is such an id. People may type a
file name or a link from their Google Drive there instead: bulk create finds the file and has the connector upload it
(upload_media) while publishing, then sends the id it got. fields_result(media=...) says what the connector uploads:
{"image": {"upload": True, "max_mb": 30}, "video": {"upload": False, "why": "<what to type instead>"}}. A field
marked media="any" takes either: each value's kind is its Drive file's type, or, for a platform id, the form each
kind's ids have (media facts {"<kind>": {"id": "<regular expression>"}}, e.g. Meta: image hashes 32 hex characters,
video ids digits); the sheet then holds {"kind", "id"} for it, which a recipe's slots turn into what is sent.
A "url" field may also say media="image" | "video" with media_into="<field key at the same level>": a web link is
sent in it as it is, while a Drive file (its name or link) or an id is sent in media_into instead (a video's
thumbnail link field that also takes the thumbnail image).

The sheet is the same for every platform, built by bulk create from the fields: a connector only gives facts about
its platform, in fields_result(sheet=...) (all optional): manager (where people change what's live, e.g. "Ads
Manager"), account ({label, help} of the account column, and the account id's form: prefix, pattern (a regular
expression for what follows the prefix), ignore (characters people may type that aren't part of it, e.g. "-") and
example, as people should be told it), and probe ({level: {field: value}} that makes an object paused: a platform
without a dry run is then checked by the paused probe while publishing, which makes each object paused, named
"[venxr check] …", and removes it again at once), and template ({"types": [the type_field values that can be
created today], "usual": [sheet column keys a usual campaign fills, e.g. "adset.targeting.age_min",
"ad.tracking_specs.1.fb_pixel"]}): every template shows these, so one is complete even when the account's own
campaigns can't be read; old types the platform no longer creates get no tab), order (column keys, or a group's
key prefix like "adset.promoted_object", in the order the platform's own manager shows them: the template and the
grid follow it level by level, anything unnamed after), names ({column key: the platform's own manager's name for it,
e.g. "adset.optimization_goal": "Performance goal"}; a list's item part as "<list key>[].<part key>"; a column with no
name keeps the header built from its key, and a named one's old header still reads), sections ({column key, or a group's
key prefix: the section of the platform's own manager it sits in, e.g. "adset.daily_budget": "Budget & schedule"}: the
template shows them in a row between the level and the headers; the most precise entry wins, a setting none names is
in "More settings", and a platform without them keeps the level row only), situation ({level: [field keys]}:
the settings that decide most of the platform's refusals, e.g. an ad set's goal and bid strategy; a refusal bulk create
learns is kept with them and warns only an object in the same situation), depends ({column key: the column key it
depends on}, e.g. "adset.optimization_goal": "adset.destination_type": the options the platform takes for the first
depend on the second as well as the kind of campaign; what bulk create learns of them is kept per value of the second,
and the dropdown follows the row's value), proven ([{"field": column key, "type": a kind of campaign, "with":
{column key: value} (the setting it depends on, or {}), "values": [options]}]: combinations the platform is known to
have taken; bulk create counts them as taken for each API version, so from the start a kind's dropdown for a
depends or proven column is what the platform took (any other value can still be typed); other columns list what was
taken first, then the rest), first ({column key: {kind of campaign: [options]}}: what that kind's dropdown lists
first, in that order, the rest after in theirs), read_me (lines added to the sheet's READ ME
after its general part: how the platform's harder settings are written), results ([{"key", "label", "help"?}]: what a
create reports beyond the ids, each a results-file column), qc (True when a sheet's objects, their create keys nested
by their dots, are the platform's own read shapes: quality checks then run on a sheet before it is published), and recipes: choices the platform's
own manager offers that its API has no single value for, as data (modules/create/recipes.py). Each is
{"id", "level", "field", "label"?, "aliases"?, "types"?, "needs"?, "sets", "drops"?}: with a label it is an option of that
field (aliases: other names people may write for it, such as an older sheet's word)
(an enum's "recipe:<id>"); without one it applies whenever the field is filled. "sets" are settings of the same
level, by field key: "{key}" is that setting's value, null leaves it out. "needs": settings a person must fill;
"types": the type_field values it is for; "drops": settings it used that aren't sent as they are; "when": conditions
on the object's other settings ({key: "filled" | "empty" | [values]}). A recipe that takes different shapes has
"variants": [{"when", "needs", "sets", "drops"}], the first whose "when" holds is used. A recipe may instead have
"slots" (columns that together become two lists, e.g. one image per placement): {"id", "level", "name", "slots":
[{"field", "sets"}], "min"?, "priority"?, "rules": "<list field>", "assets": {"<media kind>": {"list": "<list
field>", "item": {... "{id}", "{label}"}, "rule": {... "{label}"}, "sets"?}}, "types"?, "sets"?, "drops"?,
"variants"?, "replaces"? (columns it stands in for: a note when they are filled too), "says"? (words of a refusal
that names no field but is about them)}; see modules/create/recipes.py. In any recipe, "{a|b}" is the first of
those settings that is filled, and a drop "<group>.*" drops a whole group.

Write tools (run only with the write gate; X-Platform-Write / X-Meta-Write):
  create_objects(account_id, level, items) -> {"results": [create_result()]}: one batch of up to
      BATCH_SIZE items, each {"ref", "params", "parent_id", "kept"?}. A sheet has no limit: bulk create sends any
      number of rows as many batches. Per item: an id, or an error, or "unknown" (the platform may have acted:
      look it up with find_created before sending again), or "rate_limited" with retry_after seconds. A connector
      that does its own steps around a create (a form made, a video uploaded) may also answer: "keep" (anything it
      needs to remember; bulk create saves it on the row and sends it back as the item's "kept", so no step is done
      twice), "results" ({result column: value}, e.g. the form it made), "fixed" (corrections it made after a
      refusal and sent again, noted on the row), "sent_as" ({setting: what was sent instead, or None for a cell not
      sent}: what the platform was asked for when it differs from the row, e.g. a setting the platform requires,
      so the result and the after-creation check speak of what was sent), "ask" (a refusal only the person can
      settle, worded as a question) or "waiting" (not made yet, e.g. a video still processing; the error says when to
      try again).
  upload_media(account_id, kind, name, source) -> media_result(): OPTIONAL. Uploads one image or video to the
      account's media library and answers its id (and, for a video, whether the platform has finished processing it:
      "ready"; an ad made with it before then answers "waiting"). source: {"url", "headers", "size"} where the file is
      read from (a Google Drive download); the connector reads only from hosts it is told to trust
      (MEDIA_SOURCE_HOSTS), never any address given. Or, for a large video, source: {"file_url", "size"}: a short-lived
      signed https link to a copy in the install's bucket, which the platform fetches itself (the connector never
      reads it); a connector that can't take a link answers an error and the backend uploads the usual way.
  delete_empty(account_id, level, ids, since) -> {"results": [{"id", "ok"} | {"id", "error"}]}: the one delete
      a connector has. Only campaigns / ad sets / ads made at or after `since` with nothing live under them (a
      publish whose children were all refused, or the paused probe's own objects); anything else is refused and
      left alone.

Every answer is checked with problems() in the connector's tests (services/connectors/tests/create_contract.py runs
the whole contract against a connector and its fake platform)."""
from __future__ import annotations

from typing import Any

LEVELS = ("campaign", "adset", "ad")
KINDS = ("text", "int", "number", "money", "bool", "date", "datetime", "url", "id", "enum", "enum_list", "id_list",
         "text_list", "url_list", "json", "list")
MONEY_UNITS = ("major", "minor", "micros")
READ_TOOLS = ("creatable_fields", "account_limits", "find_created", "browse_objects", "read_as_creatable")
OPTIONAL_TOOLS = ("validate_tree", "resolve_values", "upload_media")
WRITE_TOOLS = ("create_objects", "delete_empty", "upload_media")
MEDIA_KINDS = ("image", "video")
BATCH_SIZE = 50    # objects in ONE create call (Meta's batch maximum); a sheet of any size goes as many calls


# ----------------------------------------------------------------------------- builders
def field(key: str, label: str, kind: str, *, required: bool = False, options: list[tuple[str, str]] | None = None,
          help: str = "", max_len: int | None = None, min: float | None = None, max: float | None = None,
          parent: bool = False, lookup: bool = False, media: str | dict[str, str] | None = None,
          items: list[dict[str, Any]] | None = None, own: bool = False, source: str | None = None,
          blank: str = "") -> dict[str, Any]:
    """One creatable field. options: (value the platform takes, what people call it) for enum / enum_list; on a text
    / text_list field they're only offered (a dropdown that still takes any value, sent as typed, so label = value).
    parent: the field that names the parent's id. lookup: resolve_values turns names people type into the ids this
    field takes. media: "image" / "video" (the value is an uploaded image's / video's id), or for a json field
    {key inside the value: "image" / "video"}. items: a list's parts, made with field() too, keyed from the item.
    own: the connector's own step rather than a platform setting (it never reads back), so the check after
    creating doesn't compare it. source ("from" in the answer): another column's key ("adset.promoted_object.
    application_id"): this field has no column of its own and takes that cell of the row as typed (the row's own,
    else one of its ad set's rows); a copy writes the value read back into that column when it is empty.
    blank: what the platform does when this setting is left out, in its own docs' words ("all devices", "no end
    date"): checks against a sheet judge an empty cell by it (without it, empty means not set)."""
    if kind not in KINDS:
        raise ValueError(f"{key}: kind {kind!r} isn't one of {', '.join(KINDS)}")
    if kind in ("enum", "enum_list") and not options:
        raise ValueError(f"{key}: an {kind} needs its options")
    if (kind == "list") != bool(items):
        raise ValueError(f"{key}: a list needs its items, and only a list has them")
    out: dict[str, Any] = {"key": key, "label": label or key, "kind": kind, "required": bool(required)}
    if items:
        out["items"] = items
    if options:
        out["options"] = [{"value": str(v), "label": str(lbl or v)} for v, lbl in options]
    for k, v in (("help", help), ("max_len", max_len), ("min", min), ("max", max), ("blank", blank)):
        if v not in (None, "", []):
            out[k] = v
    if parent:
        out["parent"] = True
    if lookup:
        out["lookup"] = True
    if media:
        kinds = [media] if isinstance(media, str) else list(media.values())
        if any(k not in MEDIA_KINDS for k in kinds) or (isinstance(media, dict) and kind != "json"):
            raise ValueError(f"{key}: media is image / video, or {{key: image / video}} on a json field")
        out["media"] = media
    if own:
        out["own"] = True
    if source:
        out["from"] = source
    return out


def fields_result(*, levels: dict[str, str], fields: dict[str, list[dict[str, Any]]], type_field: str,
                  money_unit: str, version: str, dry_run: bool, sheet: dict[str, Any] | None = None,
                  media: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """creatable_fields' answer. levels: what the platform calls each level. type_field: the campaign field whose
    value is the campaign type. version: the platform API version (learned rules are kept per version). media: what
    upload_media takes, per kind: {"upload": bool, "max_mb": int (what can be brought over, which may be less than the
    platform's own limit), "too_big": what to do with a larger file, "why": what to type when it can't upload, "also":
    other file types (MIME) it takes as that kind, e.g. ["image/gif"] for a video the platform makes of a GIF}."""
    out = {"levels": {lv: levels.get(lv, lv) for lv in LEVELS}, "fields": {lv: fields.get(lv, []) for lv in LEVELS},
           "type_field": type_field, "money_unit": money_unit, "version": str(version), "dry_run": bool(dry_run)}
    if sheet:
        out["sheet"] = sheet
    if media:
        out["media"] = media
    return out


def limits_result(*, currency: str | None, money_unit: str, time_zone: str | None,
                  min_daily_budget: int | float | None = None, max_daily_budget: int | float | None = None
                  ) -> dict[str, Any]:
    return {"currency": currency, "money_unit": money_unit, "time_zone": time_zone,
            "min_daily_budget": min_daily_budget, "max_daily_budget": max_daily_budget}


def node_result(ref: str, *, ok: bool, checked: bool = True, errors: list[dict[str, Any]] | None = None
                ) -> dict[str, Any]:
    """One dry-run node. errors: [{"field": key | None, "code": str | None, "message": str, "allowed"?: [str]}] in
    the platform's words."""
    return {"ref": ref, "ok": bool(ok) and checked, "checked": bool(checked), "errors": errors or []}


def create_result(ref: str, *, id: str | None = None, error: str | None = None, field: str | None = None,
                  code: str | None = None, unknown: bool = False, retry_after: int | None = None,
                  keep: dict[str, Any] | None = None, results: dict[str, Any] | None = None,
                  fixed: list[str] | None = None, ask: str | None = None, waiting: bool = False,
                  sent_as: dict[str, Any] | None = None) -> dict[str, Any]:
    extra = {k: v for k, v in (("keep", keep), ("results", results), ("fixed", fixed), ("sent_as", sent_as)) if v}
    if id:
        return {"ref": ref, "id": str(id), **extra}
    if ask:
        return {"ref": ref, "ask": ask, "error": error or ask, **extra}
    if waiting:
        return {"ref": ref, "waiting": True, "error": error or "Not ready yet; try again in a few minutes.", **extra}
    if unknown:
        return {"ref": ref, "unknown": True, "error": error or "No answer from the platform; it may have acted."}
    if retry_after is not None:
        return {"ref": ref, "rate_limited": True, "retry_after": int(retry_after), "error": error or "Rate limited."}
    return {"ref": ref, "error": error or "Refused.", **({"field": field} if field else {}),
            **({"code": str(code)} if code else {})}


def media_result(*, id: str | None = None, ready: bool = True, error: str | None = None) -> dict[str, Any]:
    """upload_media's answer: the platform's id for the file (ready=False: a video still processing), or why not."""
    if id:
        return {"id": str(id), "ready": bool(ready)}
    return {"error": error or "Not uploaded."}


def creatable_object(id: str, *, parent_id: str | None, params: dict[str, Any],
                     not_creatable: list[str] | None = None, notes: list[str] | None = None,
                     results: dict[str, str] | None = None) -> dict[str, Any]:
    return {"id": str(id), "parent_id": str(parent_id) if parent_id else None, "params": params,
            "not_creatable": sorted(not_creatable or []), **({"notes": list(notes)} if notes else {}),
            **({"results": dict(results)} if results else {})}


# ----------------------------------------------------------------------------- checks
def _field_problems(where: str, f: dict[str, Any]) -> list[str]:
    """One field's problems, and its list items' (where: what it sits in, for the message)."""
    out: list[str] = []
    name = f"{where}{f.get('key')}"
    m = f.get("media")
    if m and not (m in (*MEDIA_KINDS, "any") if isinstance(m, str) else
                  isinstance(m, dict) and f.get("kind") == "json" and set(m.values()) <= set(MEDIA_KINDS)):
        out.append(f"creatable_fields: {name} media {m!r}")
    if f.get("kind") not in KINDS:
        out.append(f"creatable_fields: {name} kind {f.get('kind')!r}")
    if f.get("kind") in ("enum", "enum_list") and not f.get("options"):
        out.append(f"creatable_fields: {name} has no options")
    items = f.get("items")
    if (f.get("kind") == "list") != bool(items):
        out.append(f"creatable_fields: {name} " + ("has no items" if f.get("kind") == "list" else "has items"))
    seen: set[str] = set()
    for it in items or []:
        out += _field_problems(f"{name}[].", it)
        if it.get("key") in seen:
            out.append(f"creatable_fields: {name}[].{it.get('key')} twice")
        seen.add(it.get("key"))
    return out


def _name_problems(answer: dict[str, Any]) -> list[str]:
    """sheet.names: every key a column of the sheet (a field, or a list's item part), and no two columns of a level
    given the same name (a list's parts read under the list's name: "Carousel card 2 · Headline")."""
    out: list[str] = []
    fields = answer.get("fields") or {}
    seen: dict[tuple[str, str], str] = {}
    for key, name in ((answer.get("sheet") or {}).get("names") or {}).items():
        lv, _, rest = str(key).partition(".")
        head, _, part = rest.partition("[].")
        f = next((x for x in fields.get(lv) or [] if x.get("key") == head), None)
        if f is None or (part and part not in {i.get("key") for i in f.get("items") or []}):
            out.append(f"creatable_fields: name for {key!r}: no such column")
        if part:                                         # a list item's part reads under its list's name
            continue
        if (lv, str(name).casefold()) in seen:
            out.append(f"creatable_fields: name {name!r} given to {seen[(lv, str(name).casefold())]!r} and {key!r}")
        seen[(lv, str(name).casefold())] = key
    return out


def _situation_problems(answer: dict[str, Any]) -> list[str]:
    """sheet.situation: each level's keys are fields of that level."""
    out: list[str] = []
    fields = answer.get("fields") or {}
    for lv, keys in ((answer.get("sheet") or {}).get("situation") or {}).items():
        have = {f.get("key") for f in fields.get(lv) or []}
        if lv not in LEVELS:
            out.append(f"creatable_fields: situation level {lv!r}")
        out += [f"creatable_fields: situation {lv}.{k}: no such field" for k in keys if k not in have]
    return out


def _recipe_problems(answer: dict[str, Any]) -> list[str]:
    """A connector's recipes (sheet.recipes): each names a field of its level, and every setting it writes, needs or
    drops is a field of that level (a setting inside one: its dotted key under it)."""
    out: list[str] = []
    ids: set[str] = set()
    for r in ((answer.get("sheet") or {}).get("recipes")) or []:
        name = f"creatable_fields: recipe {r.get('id')!r}"
        if not r.get("id") or r["id"] in ids:
            out.append(f"{name}: needs its own id")
        ids.add(r.get("id"))
        lv = r.get("level")
        if lv not in LEVELS:
            out.append(f"{name}: level is one of {', '.join(LEVELS)}")
            continue
        keys = {f.get("key") for f in (answer.get("fields") or {}).get(lv) or []}

        def one(n: str) -> bool:                         # a field, a setting inside one, or a group of fields
            base = n.removesuffix(".*")
            return base in keys or any(base.startswith(f"{x}.") or x.startswith(f"{base}.") for x in keys)

        def known(k: str) -> bool:                       # "a|b": each of them
            return all(one(n) for n in k.split("|"))
        slots = r.get("slots")
        if slots:
            for sl in slots:
                if sl.get("field") not in keys:
                    out.append(f"{name}: slot {sl.get('field')!r} isn't a {lv} field")
            if not known(str(r.get("rules"))):
                out.append(f"{name}: rules {r.get('rules')!r} isn't a {lv} field")
            if not r.get("assets"):
                out.append(f"{name}: needs its assets")
            for mk, a in (r.get("assets") or {}).items():
                if mk not in MEDIA_KINDS or not known(str(a.get("list"))) or not a.get("item") or not a.get("rule"):
                    out.append(f"{name}: assets {mk!r} needs a media kind, its list field, item and rule")
        elif r.get("field") not in keys:
            out.append(f"{name}: field {r.get('field')!r} isn't a {lv} field")
        shapes = r.get("variants") or [r]
        for s in shapes:
            if not slots and (not isinstance(s.get("sets"), dict) or not s["sets"]):
                out.append(f"{name}: needs the settings it sets")
            for part in ("sets", "needs", "drops", "when"):
                for k in (s.get(part) or {}) if part in ("sets", "when") else (s.get(part) or []):
                    if not known(k):
                        out.append(f"{name}: {part} {k!r} isn't a {lv} field")
    return out


def problems(tool: str, answer: Any) -> list[str]:
    """What is wrong with a tool's answer under this contract ([] = it follows it)."""
    out: list[str] = []
    if not isinstance(answer, dict):
        return [f"{tool}: the answer isn't an object"]
    if tool == "creatable_fields":
        for k in ("levels", "fields", "type_field", "money_unit", "version", "dry_run"):
            if k not in answer:
                out.append(f"creatable_fields: no {k}")
        if answer.get("money_unit") not in MONEY_UNITS:
            out.append(f"creatable_fields: money_unit is one of {', '.join(MONEY_UNITS)}")
        keys = {f.get("key") for lv in LEVELS for f in (answer.get("fields") or {}).get(lv) or []}
        if answer.get("type_field") not in keys:
            out.append("creatable_fields: type_field isn't one of the fields")
        for lv in LEVELS:
            seen: set[str] = set()
            fs = (answer.get("fields") or {}).get(lv) or []
            if not fs:
                out.append(f"creatable_fields: no fields for {lv}")
            if lv != "campaign" and not any(f.get("parent") for f in fs):
                out.append(f"creatable_fields: {lv} has no parent field")
            for f in fs:
                out += _field_problems(f"{lv}.", f)
                if f.get("key") in seen:
                    out.append(f"creatable_fields: {lv}.{f.get('key')} twice")
                seen.add(f.get("key"))
        out += _recipe_problems(answer) + _name_problems(answer) + _situation_problems(answer)
    elif tool == "account_limits":
        for k in ("currency", "money_unit", "time_zone", "min_daily_budget", "max_daily_budget"):
            if k not in answer:
                out.append(f"account_limits: no {k}")
        if answer.get("money_unit") not in MONEY_UNITS:
            out.append("account_limits: money_unit")
    elif tool == "validate_tree":
        for r in answer.get("results") or []:
            if not r.get("ref") or not isinstance(r.get("errors"), list) or "checked" not in r:
                out.append(f"validate_tree: result {r!r}")
            elif not r["ok"] and r["checked"] and not r["errors"]:
                out.append(f"validate_tree: {r['ref']} refused without saying why")
    elif tool == "create_objects":
        for r in answer.get("results") or []:
            if not r.get("ref") or not (r.get("id") or r.get("error")):
                out.append(f"create_objects: result {r!r}")
    elif tool == "find_created":
        if not all(o.get("id") and "name" in o for o in answer.get("objects") or []):
            out.append("find_created: objects need id and name")
    elif tool == "browse_objects":
        if "next_after" not in answer or not all(i.get("id") and "name" in i for i in answer.get("items") or []):
            out.append("browse_objects: items need id and name, and next_after is required")
    elif tool == "resolve_values":
        vals = answer.get("values")
        if not isinstance(vals, dict) or not all(isinstance(v, dict) and (v.get("id") if v.get("ok") else v.get("why"))
                                                 for v in vals.values()):
            out.append("resolve_values: each value needs ok with an id, or why")
    elif tool == "read_as_creatable":
        for o in answer.get("objects") or []:
            if not o.get("id") or not isinstance(o.get("params"), dict) or "not_creatable" not in o:
                out.append(f"read_as_creatable: object {o.get('id')!r}")
    elif tool == "upload_media":
        if not (answer.get("id") or answer.get("error")) or (answer.get("id") and "ready" not in answer):
            out.append("upload_media: an id with ready, or an error")
    elif tool == "delete_empty":
        if not all(r.get("id") and ("ok" in r or "error" in r) for r in answer.get("results") or []):
            out.append("delete_empty: results need id and ok or error")
    return out


def items_arg(items: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """create_objects' items, checked: one batch of 1 to BATCH_SIZE, each with a ref and params."""
    from kit import ToolError
    if not items or len(items) > BATCH_SIZE:
        raise ToolError(f"Send 1 to {BATCH_SIZE} items per call; split larger sheets into batches.")
    for it in items:
        if not it.get("ref") or not isinstance(it.get("params"), dict):
            raise ToolError("Each item needs a ref and params.")
    return items


def level_arg(level: str) -> str:
    from kit import ToolError
    if level not in LEVELS:
        raise ToolError(f"level: one of {', '.join(LEVELS)}.")
    return level
