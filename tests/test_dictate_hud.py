"""Unit tests for the non-activating Floating Dictate HUD."""

from __future__ import annotations

from hark.dictate_hud import DictateHUD, build_hud_copy, format_elapsed


def test_format_elapsed_clamps_negative_values():
    assert format_elapsed(-5) == "00:00"
    assert format_elapsed(0) == "00:00"
    assert format_elapsed(65.9) == "01:05"


def test_build_hud_copy_covers_all_four_phases():
    rec_h, rec_b = build_hud_copy("recording", mode="verbatim", elapsed_sec=12, hotkey="Alt+Shift+D")
    assert "Listening (verbatim)" in rec_h and "00:12" in rec_h
    assert "Alt+Shift+D" in rec_b

    tr_h, tr_b = build_hud_copy("transcribing", mode="smart", elapsed_sec=3.4)
    assert "Transcribing (smart) (3.4s)" in tr_h
    assert "Converting" in tr_b

    done_h, done_b = build_hud_copy("done", text="สวัสดีครับ   ทดสอบ", target_window="Visual Studio Code", pasted=True)
    assert "Pasted to Visual Studio Code" == done_h
    assert done_b == "สวัสดีครับ ทดสอบ"

    err_h, err_b = build_hud_copy("error", error="No Gemini API key available")
    assert err_h == "Dictate error"
    assert "No Gemini API key" in err_b


def test_dictate_hud_state_transitions_without_spawning_ui():
    hud = DictateHUD(enabled=False)
    assert hud.snapshot()["phase"] == "hidden"

    hud.show_recording("verbatim", hotkey="Alt+Shift+D")
    st = hud.snapshot()
    assert st["phase"] == "recording" and st["mode"] == "verbatim"

    hud.update_partial("กำลังทดสอบ", confirmed_text="สวัสดี", level=0.6)
    st = hud.snapshot()
    assert st["partial_text"] == "กำลังทดสอบ" and st["text"] == "สวัสดี" and st["level"] == 0.6
    h, b = build_hud_copy("recording", mode="verbatim", text=st["text"], partial_text=st["partial_text"])
    assert "สวัสดี กำลังทดสอบ" in b

    hud.show_transcribing("verbatim", duration_ms=2500)
    st = hud.snapshot()
    assert st["phase"] == "transcribing" and st["elapsed_sec"] == 2.5

    hud.show_result("hello world", mode="verbatim", target_window="Notepad", pasted=True, ttl=3.0)
    st = hud.snapshot()
    assert st["phase"] == "done" and st["text"] == "hello world" and st["pasted"] is True and st["hide_at"] > 0

    hud.show_error("mic busy", mode="verbatim")
    st = hud.snapshot()
    assert st["phase"] == "error" and st["error"] == "mic busy"

    hud.hide()
    assert hud.snapshot()["phase"] == "hidden"
