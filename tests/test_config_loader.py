#!/usr/bin/env python3
"""ConfigLoader._validate() の triggers/action まわりの挙動を固定するテスト。

Issue #26: action は省略可能で、省略時は "right" 扱い。
"""
import json

import pytest

from audio_score_follower.config.loader import ConfigError, ConfigLoader, is_powerpoint_path


def _write_config(tmp_path, triggers):
    config = {
        "movements": [
            {
                "id": 1,
                "xml_file": "dummy.xml",
                "built_dir": "dummy_built",
                "triggers": triggers,
            }
        ]
    }
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    return config_path


def test_missing_action_defaults_to_right(tmp_path):
    config_path = _write_config(tmp_path, [{"measure": 1, "note": "開始"}])
    loader = ConfigLoader(str(config_path))
    assert loader.movements[0]["triggers"][0]["action"] == "right"


def test_explicit_left_is_preserved(tmp_path):
    config_path = _write_config(tmp_path, [{"measure": 1, "action": "left"}])
    loader = ConfigLoader(str(config_path))
    assert loader.movements[0]["triggers"][0]["action"] == "left"


def test_invalid_action_is_rejected(tmp_path):
    config_path = _write_config(tmp_path, [{"measure": 1, "action": "foo"}])
    with pytest.raises(ConfigError):
        ConfigLoader(str(config_path))


def test_optional_author_is_preserved(tmp_path):
    """`author`（解説を書いた人）は任意項目。検証せずそのまま通す。"""
    config_path = _write_config(
        tmp_path, [{"measure": 1, "note": "不気味な導入", "author": "平（指揮）"}]
    )
    loader = ConfigLoader(str(config_path))
    trig = loader.movements[0]["triggers"][0]
    assert trig["author"] == "平（指揮）"
    assert trig["action"] == "right"


def test_author_is_optional(tmp_path):
    config_path = _write_config(tmp_path, [{"measure": 1, "note": "開始"}])
    loader = ConfigLoader(str(config_path))
    assert "author" not in loader.movements[0]["triggers"][0]


# ---- video movements -----------------------------------------------------

def test_video_path_is_resolved_relative_to_config(tmp_path):
    (tmp_path / "scenes").mkdir()
    (tmp_path / "scenes" / "01.mp4").write_bytes(b"")
    config_path = _write_config(tmp_path, [{"measure": 1, "video": "scenes/01.mp4"}])
    loader = ConfigLoader(str(config_path))
    trig = loader.movements[0]["triggers"][0]
    assert trig["video"] == str((tmp_path / "scenes" / "01.mp4").resolve())
    # A video trigger carries no key action.
    assert "action" not in trig
    assert loader.has_video_movements()


def test_missing_video_file_is_rejected(tmp_path):
    config_path = _write_config(tmp_path, [{"measure": 1, "video": "nope.mp4"}])
    with pytest.raises(ConfigError, match="ファイルが見つかりません"):
        ConfigLoader(str(config_path))


def test_video_and_action_together_are_rejected(tmp_path):
    (tmp_path / "01.mp4").write_bytes(b"")
    config_path = _write_config(
        tmp_path, [{"measure": 1, "video": "01.mp4", "action": "right"}]
    )
    with pytest.raises(ConfigError, match="同時に指定できません"):
        ConfigLoader(str(config_path))


def test_mixing_video_and_slide_triggers_in_a_movement_is_rejected(tmp_path):
    # 聴衆画面は楽章ごとにスライドか動画の一方しか出さない
    (tmp_path / "01.mp4").write_bytes(b"")
    config_path = _write_config(
        tmp_path, [{"measure": 1, "video": "01.mp4"}, {"measure": 5}]
    )
    with pytest.raises(ConfigError, match="混在"):
        ConfigLoader(str(config_path))


def test_slides_only_config_has_no_video_movements(tmp_path):
    config_path = _write_config(tmp_path, [{"measure": 1}])
    assert not ConfigLoader(str(config_path)).has_video_movements()


# ---- movements[].slide_url（楽章ごとのデッキ）

def test_slide_url_on_slides_movement_is_accepted(tmp_path):
    config_path = _write_config(tmp_path, [{"measure": 1}])
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["movements"][0]["slide_url"] = "https://docs.google.com/presentation/d/ABC/edit"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    loader = ConfigLoader(str(config_path))
    assert loader.movements[0]["slide_url"].endswith("/ABC/edit")


def test_slide_url_on_video_movement_is_rejected(tmp_path):
    (tmp_path / "a.mp4").write_bytes(b"")
    config_path = _write_config(tmp_path, [{"measure": 1, "video": "a.mp4"}])
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["movements"][0]["slide_url"] = "https://docs.google.com/presentation/d/ABC/edit"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ConfigError, match="slide_url"):
        ConfigLoader(str(config_path))


@pytest.mark.parametrize("bad", ["", "   ", 123])
def test_empty_or_non_string_slide_url_is_rejected(tmp_path, bad):
    config_path = _write_config(tmp_path, [{"measure": 1}])
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["movements"][0]["slide_url"] = bad
    config_path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ConfigError, match="slide_url"):
        ConfigLoader(str(config_path))


# ---- movements[].input_wav（楽章ごとの音源）

def test_input_wav_is_resolved_relative_to_config(tmp_path):
    config_path = _write_config(tmp_path, [{"measure": 1}])
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["movements"][0]["input_wav"] = "rec/4.mp3"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    loader = ConfigLoader(str(config_path))
    # 存在チェックはしない（マイクモードでは不要。ファイル入力の起動時に検証する）
    assert loader.movements[0]["input_wav"] == str((tmp_path / "rec" / "4.mp3").resolve())


@pytest.mark.parametrize("bad", ["", 3])
def test_empty_or_non_string_input_wav_is_rejected(tmp_path, bad):
    config_path = _write_config(tmp_path, [{"measure": 1}])
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["movements"][0]["input_wav"] = bad
    config_path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ConfigError, match="input_wav"):
        ConfigLoader(str(config_path))


# ------------------------------------------------- 動画再生の楽章（追随なし）
def _write_playback(tmp_path, **extra):
    (tmp_path / "movie").mkdir(exist_ok=True)
    (tmp_path / "movie" / "m3.mp4").write_bytes(b"\x00")
    movement = {"id": 3, "video": "movie/m3.mp4", **extra}
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"movements": [movement]}), encoding="utf-8")
    return path


def test_playback_movement_needs_no_score_or_build(tmp_path):
    from audio_score_follower.config.loader import is_playback_movement, is_video_movement

    loader = ConfigLoader(str(_write_playback(tmp_path)))
    (m,) = loader.movements
    assert m["video"] == str((tmp_path / "movie" / "m3.mp4").resolve())
    assert "xml_file" not in m  # 楽譜の自動検出もしない
    assert is_playback_movement(m) and is_video_movement(m)
    assert loader.has_video_movements()


@pytest.mark.parametrize("key, value", [
    ("triggers", []), ("slide_url", "https://x"),
    ("xml_file", "a.mxl"), ("built_dir", "b"),
])
def test_playback_movement_rejects_tracking_keys(tmp_path, key, value):
    with pytest.raises(ConfigError, match=key):
        ConfigLoader(str(_write_playback(tmp_path, **{key: value})))


def test_playback_movement_missing_video_is_rejected(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"movements": [{"id": 3, "video": "none.mp4"}]}), encoding="utf-8")
    with pytest.raises(ConfigError, match="見つかりません"):
        ConfigLoader(str(path))


def test_playback_movement_may_have_a_recording(tmp_path):
    # 音源ファイル入力で動画と一緒に流す録音。存在確認は起動時の validate が行う
    loader = ConfigLoader(str(_write_playback(tmp_path, input_wav="rec/3.mp3")))
    assert loader.movements[0]["input_wav"] == str((tmp_path / "rec" / "3.mp3").resolve())


def test_powerpoint_slide_url_is_resolved_against_the_config(tmp_path):
    config_path = _write_config(tmp_path, [{"measure": 1}])
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["movements"][0]["slide_url"] = "slides/m1.pptx"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    loader = ConfigLoader(str(config_path))
    assert loader.movements[0]["slide_url"] == str((tmp_path / "slides" / "m1.pptx").resolve())


@pytest.mark.parametrize("deck, expected", [
    ("C:/a/b.pptx", True), ("b.PPTX", True), ("b.ppsx ", True),
    ("https://example.com/b.pptx", False), ("docs.google.com/presentation/d/A", False),
    ("", False), (None, False),
])
def test_is_powerpoint_path(deck, expected):
    assert is_powerpoint_path(deck) is expected


# ---- movements[].title_note（デッキ 1 枚目の文言）

def test_title_note_is_kept_and_must_be_text(tmp_path):
    path = _write_config(tmp_path, [{"measure": 1}])
    config = json.loads(path.read_text(encoding="utf-8"))
    config["movements"][0]["title_note"] = "第4楽章\n断頭台への行進"
    path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    assert ConfigLoader(str(path)).movements[0]["title_note"] == "第4楽章\n断頭台への行進"

    config["movements"][0]["title_note"] = 4
    path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ConfigError, match="title_note"):
        ConfigLoader(str(path))
