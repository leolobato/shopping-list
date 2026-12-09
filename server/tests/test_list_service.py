from sqlalchemy import select

from shopping_server.models import OpLog


def op(op_id, type_, **payload):
    return {"op_id": op_id, "type": type_, "payload": payload}


async def apply(service, env, *ops, household=None, user=None):
    return await service.apply_ops(household or env.hid, user or env.uid, list(ops))


async def test_create_and_get_list(service, env):
    seq, results = await apply(
        service,
        env,
        op("o1", "group.create", id="g1", name="Produce"),
        op("o2", "item.create", id="i1", text="Milk"),
        op("o3", "item.create", id="i2", text="Apples", group_id="g1", note="3 pcs"),
    )
    assert seq == 1
    assert [r.status for r in results] == ["applied"] * 3
    snap = await service.get_list(env.hid)
    assert snap.seq == 1
    assert [g.name for g in snap.groups] == ["Produce"]
    assert {i.id: (i.group_id, i.note, i.created_by) for i in snap.items} == {
        "i1": (None, None, "u1"),
        "i2": ("g1", "3 pcs", "u1"),
    }


async def test_seq_increments_once_per_request(service, env):
    seq, _ = await apply(service, env, op("a", "item.create", id="i1", text="a"),
                         op("b", "item.create", id="i2", text="b"))  # fmt: skip
    assert seq == 1
    seq, _ = await apply(service, env, op("c", "item.create", id="i3", text="c"))
    assert seq == 2


async def test_seq_unchanged_when_nothing_applied(service, env):
    await apply(service, env, op("a", "item.create", id="i1", text="a"))
    seq, results = await apply(service, env, op("a", "item.create", id="i1", text="a"),
                               op("b", "item.delete", id="missing"))  # fmt: skip
    assert seq == 1
    assert [r.status for r in results] == ["duplicate", "noop"]


async def test_idempotent_retry(service, env):
    first = op("a", "item.create", id="i1", text="Milk")
    await apply(service, env, first)
    seq, results = await apply(service, env, first)
    assert results[0].status == "duplicate"
    assert seq == 1
    assert len((await service.get_list(env.hid)).items) == 1


async def test_duplicate_op_id_within_same_request(service, env):
    _, results = await apply(
        service, env, op("a", "item.create", id="i1", text="x"), op("a", "item.create", id="i2", text="y")
    )
    assert [r.status for r in results] == ["applied", "duplicate"]


async def test_op_id_used_by_other_household_is_error(service, env):
    await apply(service, env, op("a", "item.create", id="i1", text="x"))
    _, results = await apply(service, env, op("a", "item.create", id="i9", text="x"),
                             household=env.hid2, user=env.uid2)  # fmt: skip
    assert results[0].status == "error"


async def test_ops_on_deleted_targets_are_noops(service, env):
    await apply(service, env, op("c", "item.create", id="i1", text="x"), op("d", "item.delete", id="i1"))
    _, results = await apply(
        service,
        env,
        op("1", "item.update", id="i1", text="y"),
        op("2", "item.check", id="i1", checked=True),
        op("3", "item.move", id="i1", group_id=None, position=1),
        op("4", "item.delete", id="i1"),
        op("5", "group.update", id="gx", name="n"),
        op("6", "group.delete", id="gx"),
        op("7", "item.create", id="i2", text="z", group_id="gx"),
    )
    assert [r.status for r in results] == ["noop"] * 7
    assert (await service.get_list(env.hid)).items == []


async def test_move_into_deleted_group_is_noop(service, env):
    await apply(service, env, op("a", "item.create", id="i1", text="x"))
    _, results = await apply(service, env, op("b", "item.move", id="i1", group_id="gone", position=1))
    assert results[0].status == "noop"


async def test_create_with_existing_id_is_noop(service, env):
    await apply(service, env, op("a", "item.create", id="i1", text="x"))
    _, results = await apply(service, env, op("b", "item.create", id="i1", text="other"))
    assert results[0].status == "noop"
    assert (await service.get_list(env.hid)).items[0].text == "x"


async def test_cross_household_ids_rejected(service, env):
    await apply(service, env, op("a", "group.create", id="g1", name="G"),
                op("b", "item.create", id="i1", text="x", group_id="g1"))  # fmt: skip
    _, results = await apply(
        service,
        env,
        op("1", "item.create", id="i1", text="steal"),
        op("2", "item.update", id="i1", text="steal"),
        op("3", "item.check", id="i1", checked=True),
        op("4", "item.delete", id="i1"),
        op("5", "item.create", id="n1", text="x", group_id="g1"),
        op("6", "group.create", id="g1", name="steal"),
        op("7", "group.update", id="g1", name="steal"),
        op("8", "group.delete", id="g1"),
        household=env.hid2,
        user=env.uid2,
    )
    assert [r.status for r in results] == ["error"] * 8
    snap = await service.get_list(env.hid)
    assert [i.text for i in snap.items] == ["x"]
    assert [g.name for g in snap.groups] == ["G"]
    assert (await service.get_list(env.hid2)).items == []
    assert (await service.get_seq(env.hid2)) == 0


async def test_cross_household_move_into_foreign_group_rejected(service, env):
    await apply(service, env, op("a", "group.create", id="g1", name="G"))
    await apply(service, env, op("b", "item.create", id="x", text="mine"), household=env.hid2, user=env.uid2)
    _, results = await apply(service, env, op("c", "item.move", id="x", group_id="g1", position=1),
                             household=env.hid2, user=env.uid2)  # fmt: skip
    assert results[0].status == "error"


async def test_invalid_payloads_are_per_op_errors(service, env):
    seq, results = await apply(
        service,
        env,
        op("1", "item.create", id="i1", text="   "),
        op("2", "bogus.type"),
        {"type": "item.delete", "payload": {"id": "x"}},
        op("3", "item.check", id="i1", checked="maybe"),
        op("4", "item.create", id="ok", text="fine"),
    )
    assert [r.status for r in results] == ["error", "error", "error", "error", "applied"]
    assert results[2].op_id == ""
    assert seq == 1


async def test_errors_are_not_recorded_so_fixed_retry_works(service, env):
    _, r = await apply(service, env, op("a", "item.create", id="i1", text=""))
    assert r[0].status == "error"
    _, r = await apply(service, env, op("a", "item.create", id="i1", text="ok"))
    assert r[0].status == "applied"


async def test_update_note_semantics(service, env):
    await apply(service, env, op("a", "item.create", id="i1", text="x", note="n"))
    await apply(service, env, op("b", "item.update", id="i1", text="y"))
    item = (await service.get_list(env.hid)).items[0]
    assert (item.text, item.note) == ("y", "n")
    await apply(service, env, op("c", "item.update", id="i1", note=None))
    assert (await service.get_list(env.hid)).items[0].note is None


async def test_check_uncheck(service, env):
    await apply(service, env, op("a", "item.create", id="i1", text="x"))
    await apply(service, env, op("b", "item.check", id="i1", checked=True))
    first = (await service.get_list(env.hid)).items[0].checked_at
    assert first is not None
    await apply(service, env, op("c", "item.check", id="i1", checked=True))
    assert (await service.get_list(env.hid)).items[0].checked_at == first
    await apply(service, env, op("d", "item.check", id="i1", checked=False))
    assert (await service.get_list(env.hid)).items[0].checked_at is None


async def test_move_between_groups_and_root(service, env):
    await apply(service, env, op("a", "group.create", id="g1", name="G"),
                op("b", "item.create", id="i1", text="x"))  # fmt: skip
    await apply(service, env, op("c", "item.move", id="i1", group_id="g1", position=7.5))
    item = (await service.get_list(env.hid)).items[0]
    assert (item.group_id, item.position) == ("g1", 7.5)
    await apply(service, env, op("d", "item.move", id="i1", group_id=None, position=2.0))
    item = (await service.get_list(env.hid)).items[0]
    assert (item.group_id, item.position) == (None, 2.0)


async def test_group_delete_cascades_only_its_items(service, env):
    await apply(
        service,
        env,
        op("a", "group.create", id="g1", name="G1"),
        op("b", "group.create", id="g2", name="G2"),
        op("c", "item.create", id="i1", text="in g1", group_id="g1"),
        op("d", "item.create", id="i2", text="in g1 checked", group_id="g1"),
        op("e", "item.create", id="i3", text="in g2", group_id="g2"),
        op("f", "item.create", id="i4", text="root"),
    )
    _, results = await apply(service, env, op("g", "group.delete", id="g1"))
    assert results[0].status == "applied"
    snap = await service.get_list(env.hid)
    assert [g.id for g in snap.groups] == ["g2"]
    assert sorted(i.id for i in snap.items) == ["i3", "i4"]


async def test_group_delete_then_item_op_in_same_request(service, env):
    await apply(service, env, op("a", "group.create", id="g1", name="G"),
                op("b", "item.create", id="i1", text="x", group_id="g1"))  # fmt: skip
    _, results = await apply(
        service, env, op("c", "group.delete", id="g1"), op("d", "item.check", id="i1", checked=True)
    )
    assert [r.status for r in results] == ["applied", "noop"]


async def test_clear_completed_only_listed_and_checked(service, env):
    await apply(
        service,
        env,
        op("a", "item.create", id="i1", text="checked listed"),
        op("b", "item.create", id="i2", text="unchecked meanwhile"),
        op("c", "item.create", id="i3", text="checked not listed"),
        op("d", "item.check", id="i1", checked=True),
        op("e", "item.check", id="i2", checked=True),
        op("f", "item.check", id="i3", checked=True),
    )
    await apply(service, env, op("g", "item.check", id="i2", checked=False))  # someone unchecks
    _, results = await apply(service, env, op("h", "items.clear_completed", ids=["i1", "i2", "nope"]))
    assert results[0].status == "applied"
    assert sorted(i.id for i in (await service.get_list(env.hid)).items) == ["i2", "i3"]
    _, results = await apply(service, env, op("i", "items.clear_completed", ids=["i2"]))
    assert results[0].status == "noop"


async def test_clear_completed_ignores_other_households(service, env):
    await apply(service, env, op("a", "item.create", id="i1", text="x"),
                op("b", "item.check", id="i1", checked=True))  # fmt: skip
    await apply(service, env, op("c", "items.clear_completed", ids=["i1"]), household=env.hid2, user=env.uid2)
    assert len((await service.get_list(env.hid)).items) == 1


async def test_position_append_per_container(service, env):
    await apply(
        service,
        env,
        op("a", "group.create", id="g1", name="G"),
        op("b", "item.create", id="r1", text="r1"),
        op("c", "item.create", id="r2", text="r2"),
        op("d", "item.create", id="x1", text="x1", group_id="g1"),
        op("e", "item.create", id="r3", text="r3"),
        op("f", "group.create", id="g2", name="G2"),
    )
    snap = await service.get_list(env.hid)
    pos = {i.id: i.position for i in snap.items}
    assert (pos["r1"], pos["r2"], pos["r3"], pos["x1"]) == (1.0, 2.0, 3.0, 1.0)
    assert [(g.id, g.position) for g in snap.groups] == [("g1", 1.0), ("g2", 2.0)]


async def test_position_explicit_midpoint_kept(service, env):
    await apply(service, env, op("a", "item.create", id="i1", text="a"), op("b", "item.create", id="i2", text="b"),
                op("c", "item.create", id="i3", text="c", position=1.5))  # fmt: skip
    snap = await service.get_list(env.hid)
    assert [(i.id, i.position) for i in snap.items] == [("i1", 1.0), ("i3", 1.5), ("i2", 2.0)]


async def test_position_renumber_when_gap_too_small(service, env):
    await apply(service, env, op("a", "item.create", id="i1", text="a"), op("b", "item.create", id="i2", text="b"),
                op("c", "item.create", id="i3", text="c"))  # fmt: skip
    await apply(service, env, op("d", "item.move", id="i3", group_id=None, position=1.0 + 1e-12))
    snap = await service.get_list(env.hid)
    assert [(i.id, i.position) for i in snap.items] == [("i1", 1.0), ("i3", 2.0), ("i2", 3.0)]


async def test_group_position_renumber_and_update(service, env):
    await apply(service, env, op("a", "group.create", id="g1", name="A"), op("b", "group.create", id="g2", name="B"))
    await apply(service, env, op("c", "group.update", id="g2", position=1.0 + 1e-12, name="B2"))
    snap = await service.get_list(env.hid)
    assert [(g.id, g.name, g.position) for g in snap.groups] == [("g1", "A", 1.0), ("g2", "B2", 2.0)]


async def test_group_source_fields(service, env):
    await apply(service, env, op("a", "group.create", id="g1", name="Pasta", source="recipe",
                                 source_url="https://example.com/r"))  # fmt: skip
    g = (await service.get_list(env.hid)).groups[0]
    assert (g.source, g.source_url) == ("recipe", "https://example.com/r")


async def test_ops_logged(service, env):
    await apply(service, env, op("a", "item.create", id="i1", text="x"))
    async with env.app.state.session_factory() as s:
        row = (await s.scalars(select(OpLog))).one()
    assert (row.op_id, row.household_id, row.user_id, row.seq, row.type) == ("a", "h1", "u1", 1, "item.create")


async def test_lists_are_isolated(service, env):
    await apply(service, env, op("a", "item.create", id="i1", text="x"))
    assert (await service.get_list(env.hid2)).items == []


async def test_publishes_after_commit_only_when_changed(service, env):
    hub = env.app.state.events
    with hub.subscribe(env.hid) as q, hub.subscribe(env.hid2) as other:
        await apply(service, env, op("a", "item.create", id="i1", text="x"))
        assert q.get_nowait() == 1
        await apply(service, env, op("a", "item.create", id="i1", text="x"))  # duplicate
        assert q.empty()
        assert other.empty()
