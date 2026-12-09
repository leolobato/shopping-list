"""Resolves the item/group references assistants pass to MCP tools ("milk", "Pasta night", or an id).

Matching order for each reference: exact id → case-insensitive exact name → unique name prefix → unique "contains"
match. When a tier has several matches, an optional `prefer` predicate may pick a single one (e.g. the unchecked
"Milk" when checking items off); otherwise the reference is ambiguous and the error lists the candidates with their
ids so the assistant can retry precisely.
"""

from collections.abc import Callable, Sequence

from shopping_server.schemas.ops import GroupOut, ItemOut, ListSnapshot

MAX_LISTED = 10


class ResolveError(Exception):
    """A reference was not found or was ambiguous; the message is meant for the assistant."""


def normalize(text: str) -> str:
    return " ".join(text.casefold().split())


def resolve_one[T](
    ref: str,
    candidates: Sequence[T],
    *,
    kind: str,
    id_of: Callable[[T], str],
    name_of: Callable[[T], str],
    describe: Callable[[T], str],
    prefer: Callable[[T], bool] | None = None,
    fuzzy: bool = True,
) -> T:
    raw = ref.strip()
    if not raw:
        raise ResolveError(f"Empty {kind} reference.")
    for c in candidates:
        if id_of(c) == raw:
            return c
    needle = normalize(raw)
    tiers: list[Callable[[str], bool]] = [lambda name: name == needle]
    if fuzzy:
        tiers += [lambda name: name.startswith(needle), lambda name: needle in name]
    for matches_name in tiers:
        matches = [c for c in candidates if matches_name(normalize(name_of(c)))]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            if prefer is not None:
                preferred = [c for c in matches if prefer(c)]
                if len(preferred) == 1:
                    return preferred[0]
            listed = "; ".join(describe(c) for c in matches[:MAX_LISTED])
            more = f" (and {len(matches) - MAX_LISTED} more)" if len(matches) > MAX_LISTED else ""
            raise ResolveError(f'"{raw}" matches {len(matches)} {kind}s: {listed}{more}. Use the exact name or the id.')
    raise ResolveError(f'No {kind} matches "{raw}".')


def resolve_many[T](refs: Sequence[str], resolve: Callable[[str], T], *, id_of: Callable[[T], str]) -> list[T]:
    """Resolves every reference (collecting all problems into one error) and drops duplicates."""
    found: list[T] = []
    seen: set[str] = set()
    problems: list[str] = []
    for ref in refs:
        try:
            target = resolve(ref)
        except ResolveError as exc:
            problems.append(str(exc))
            continue
        if id_of(target) not in seen:
            seen.add(id_of(target))
            found.append(target)
    if problems:
        raise ResolveError(" ".join(problems))
    return found


def group_names(snapshot: ListSnapshot) -> dict[str, str]:
    return {g.id: g.name for g in snapshot.groups}


def describe_item(item: ItemOut, groups: dict[str, str]) -> str:
    where = groups.get(item.group_id, "?") if item.group_id else "Root"
    state = ", checked" if item.checked_at else ""
    return f'"{item.text}" (in {where}{state}, id {item.id})'


def describe_group(group: GroupOut) -> str:
    return f'"{group.name}" (id {group.id})'


def resolve_items(
    snapshot: ListSnapshot, refs: Sequence[str], *, prefer: Callable[[ItemOut], bool] | None = None
) -> list[ItemOut]:
    groups = group_names(snapshot)

    def one(ref: str) -> ItemOut:
        return resolve_one(
            ref,
            snapshot.items,
            kind="item",
            id_of=lambda i: i.id,
            name_of=lambda i: i.text,
            describe=lambda i: describe_item(i, groups),
            prefer=prefer,
        )

    return resolve_many(refs, one, id_of=lambda i: i.id)


def resolve_group(snapshot: ListSnapshot, ref: str, *, fuzzy: bool = True) -> GroupOut:
    return resolve_one(
        ref,
        snapshot.groups,
        kind="group",
        id_of=lambda g: g.id,
        name_of=lambda g: g.name,
        describe=describe_group,
        fuzzy=fuzzy,
    )


def find_group(snapshot: ListSnapshot, ref: str) -> GroupOut | None:
    """Exact id or exact (case-insensitive) name only; None when missing. Ambiguous exact names still raise."""
    try:
        return resolve_group(snapshot, ref, fuzzy=False)
    except ResolveError:
        needle = normalize(ref)
        if any(normalize(g.name) == needle for g in snapshot.groups):
            raise
        return None
