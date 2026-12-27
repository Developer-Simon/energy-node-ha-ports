import pytest

from ha_ports_builder.polling import Target, coordinator_names, parse_target, validate_polling


def block(interval=("coordinator:Live",), default_s=300, **extra):
    return {"interval": {"default_s": default_s, "targets": list(interval)}, **extra}


def diagnostic(*targets, default_multiplier=12):
    return {"default_multiplier": default_multiplier, "targets": list(targets)}


def test_parse_target_kinds():
    assert parse_target("coordinator:*") == Target("coordinator", "*")
    assert parse_target("coordinator:Live") == Target("coordinator", "Live")
    assert parse_target("options:scan_interval:min") == Target("options", "scan_interval", "min")
    assert parse_target("data:poll:h") == Target("data", "poll", "h")


@pytest.mark.parametrize("text", [
    "", "coordinator", "coordinator:", "coordinator:a b", "coordinator:Live:s",
    "options:scan_interval", "options:scan_interval:ms", "options::s", "entity:Live", 5, None,
])
def test_parse_target_rejects(text):
    with pytest.raises(ValueError, match="unknown polling target"):
        parse_target(text)


def test_valid_blocks_are_returned_unchanged():
    simple = block(["coordinator:*"], 3600)
    both = block(diagnostic=diagnostic("options:firmware_interval:min"))
    assert validate_polling(simple, 3600) is simple
    assert validate_polling(both, 60) is both
    assert coordinator_names(simple) == set()
    assert coordinator_names(both) == {"Live"}


@pytest.mark.parametrize("polling, message", [
    ([], "needs the field interval"),
    ({"diagnostic": diagnostic("coordinator:Slow")}, "needs the field interval"),
    (block(other=1), "unknown fields: other"),
    (block(default_s=59), "default_s must be a number of at least 60"),
    (block(default_s=True), "default_s must be a number"),
    (block(default_s="300"), "default_s must be a number"),
    (block(default_s=float("nan")), "default_s must be a number"),
    (block([]), "at least one target"),
    ({"interval": {"default_s": 300, "targets": "coordinator:*"}}, "at least one target"),
    ({"interval": {"targets": ["coordinator:*"]}}, "exactly the fields default_s and targets"),
    (block(["coordinator:Live", "coordinator:Live"]), "lists coordinator:Live twice"),
    (block(["coordinator:*", "coordinator:Live"]), "already covers every coordinator"),
    (block(diagnostic=diagnostic("coordinator:Slow", default_multiplier=0.5)), "default_multiplier must be"),
    (block(diagnostic=diagnostic("coordinator:Live")), "both polling parts: coordinator:Live"),
    (block(["options:x:s"], diagnostic=diagnostic("options:x:min")), "both polling parts: options:x"),
    (block(["coordinator:*"], diagnostic=diagnostic("options:x:min")), "cannot be combined"),
    (block(diagnostic=diagnostic("coordinator:*")), "cannot be combined"),
])
def test_invalid_blocks_are_rejected(polling, message):
    with pytest.raises(ValueError, match=message):
        validate_polling(polling, 60)
