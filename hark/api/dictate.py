"""Voice-Dictate (OpenWhispr-Plus) domain router."""

from __future__ import annotations

import asyncio
import base64
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Callable, Optional

from hark.http import HttpError, Router


def _dictate_hud():
    try:
        from hark.dictate_hud import DICTATE_HUD
        return DICTATE_HUD
    except Exception:
        return None


_DICTATE_LOCK = threading.Lock()
_LIVE_DICTATE_SESSION: Any = None


def _try_start_live_dictate(core: Any, eng: Any, resolved: str, hud: Any, hotkey_label: str) -> Optional[Any]:
    """Start live streaming STT or Live Translate when running on Windows with websockets + WinMicRecorder."""
    if os.name != "nt" or os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    try:
        from hark.agent.dictate import WinMicRecorder
        if not isinstance(eng.recorder, WinMicRecorder):
            return None
        from hark.agent.dictate_live import LiveTranscribeSession
        from hark.llm.models import MODEL_REGISTRY
        import websockets  # noqa: F401
    except Exception:
        return None
    pool_mod = core._pool()
    keys = pool_mod.load_pool_keys()
    if not keys:
        return None
    is_translate = resolved == "translate_en"
    subsystem = "dictate_translate" if is_translate else "dictate_live"
    live_ladder = MODEL_REGISTRY.ladder_for(subsystem) or (
        ("gemini-4-live-translate", "gemini-3.5-live-translate-preview")
        if is_translate else ("gemini-3.5-transcribe-live",)
    )
    model_id = live_ladder[0]
    last_emit = [0.0]
    last_level_emit = [0.0]

    def _on_update(confirmed: str, interim: str, level: float) -> None:
        if hud is not None:
            hud.update_partial(interim, confirmed_text=confirmed, level=level)
        now = time.monotonic()
        if (now - last_level_emit[0]) >= 0.066:
            last_level_emit[0] = now
            core.PROGRESS_BUS.emit("dictate", "level", "", status="working", meta={"rms": round(float(level or 0.0), 3)})
        preview = " ".join(p for p in (confirmed, interim) if p).strip()
        if preview and (now - last_emit[0]) >= 0.25:
            last_emit[0] = now
            core.PROGRESS_BUS.emit("dictate", "partial", preview[:160], status="working")

    def _on_model_change(active_model: str) -> None:
        if hud is not None and hasattr(hud, "set_model"):
            hud.set_model(active_model)

    sess = LiveTranscribeSession(
        api_keys=keys,
        models=live_ladder,
        mode=resolved,
        target_language="en",
        pool=pool_mod.POOL,
        on_update=_on_update,
        on_model_change=_on_model_change,
    )
    sess.start()
    if hud is not None:
        hud.show_recording(resolved, hotkey=hotkey_label, model=model_id)
    core.PROGRESS_BUS.emit("dictate", "recording", f"Dictate live started ({resolved})", status="working")
    return sess


def _toggle_dictate_sync(core: Any, mode: Optional[str], auto_paste: bool) -> dict[str, Any]:
    global _LIVE_DICTATE_SESSION
    with _DICTATE_LOCK:
        eng = core.get_dictate_engine()
        settings = core.load_settings()
        hud = _dictate_hud()
        resolved = str(mode or core._DICTATE_MODE or settings.get("dictate_default_mode") or "smart").strip().lower()
        if resolved not in core.DICTATE_MODES:
            raise ValueError(f"Unsupported dictate mode '{resolved}'. Valid: {sorted(core.DICTATE_MODES)}")
        hotkey_label = str(
            (settings.get("hotkey_translate") or "Alt+Shift+T")
            if resolved == "translate_en"
            else (settings.get("hotkey_dictate") or "Alt+Shift+D")
        )
        core._DICTATE_MODE = resolved

        if _LIVE_DICTATE_SESSION is None and not eng.recorder.is_recording:
            try:
                live_sess = _try_start_live_dictate(core, eng, resolved, hud, hotkey_label)
                if live_sess is not None:
                    _LIVE_DICTATE_SESSION = live_sess
                    return {"ok": True, "recording": True, "phase": "recording", "mode": resolved, "live": True}
            except Exception:
                _LIVE_DICTATE_SESSION = None
            try:
                eng.recorder.start()
            except Exception as exc:
                if hud is not None:
                    hud.show_error(str(exc), mode=resolved)
                core.PROGRESS_BUS.emit("dictate", "error", str(exc), status="error", meta={"mode": resolved})
                return {"ok": False, "recording": False, "mode": resolved, "error": str(exc)}
            if hud is not None:
                hud.show_recording(resolved, hotkey=hotkey_label)
            core.PROGRESS_BUS.emit("dictate", "recording", f"Dictate started ({resolved})", status="working")
            return {"ok": True, "recording": True, "phase": "recording", "mode": resolved}

        wav_path: Optional[Path] = None
        live_sess = _LIVE_DICTATE_SESSION
        _LIVE_DICTATE_SESSION = None
        try:
            active_win = ""
            try:
                active_win = core._tools().active_window({}).get("title", "")
            except Exception:
                pass

            if live_sess is not None:
                live_res = live_sess.stop()
                dur_ms = int(live_res.get("duration_ms") or 0)
                if hud is not None:
                    hud.show_transcribing(resolved, duration_ms=dur_ms)
                core.PROGRESS_BUS.emit("dictate", "transcribing", f"Finalizing ({resolved})…", pct=65, status="working")
                live_text = str(live_res.get("text") or "").strip()
                used_subsystem = "dictate_translate" if live_res.get("translated") else "dictate_live"
                used_model = str(live_res.get("model") or "gemini-3.5-transcribe-live")
                if live_text:
                    try:
                        from hark.llm.models import MODEL_REGISTRY
                        MODEL_REGISTRY.record_usage(used_model, subsystem=used_subsystem, ok=True)
                    except Exception:
                        pass
                    entry = eng.process_text(
                        live_text,
                        mode=resolved,
                        active_window=active_win,
                        auto_paste=auto_paste,
                        duration_ms=dur_ms,
                        already_translated=bool(live_res.get("translated")),
                        source_text=str(live_res.get("source_text") or ""),
                        restore_clipboard=bool(core.load_settings().get("dictate_restore_clipboard", True)),
                    )
                elif live_res.get("pcm_bytes"):
                    try:
                        from hark.llm.models import MODEL_REGISTRY
                        MODEL_REGISTRY.record_usage(used_model, subsystem=used_subsystem, ok=False)
                    except Exception:
                        pass
                    from hark.agent.dictate_live import pcm_to_wav_bytes
                    fd, raw = tempfile.mkstemp(prefix="hark_dictate_fb_", suffix=".wav")
                    os.close(fd)
                    wav_path = Path(raw)
                    wav_path.write_bytes(pcm_to_wav_bytes(live_res["pcm_bytes"]))
                    entry = eng.dictate_from_wav(
                        wav_path, mode=resolved, active_window=active_win, auto_paste=auto_paste, duration_ms=dur_ms
                    )
                else:
                    raise RuntimeError("No audio captured from microphone")
            else:
                wav_path, dur_ms = eng.recorder.stop()
                if hud is not None:
                    hud.show_transcribing(resolved, duration_ms=dur_ms)
                core.PROGRESS_BUS.emit("dictate", "transcribing", f"Transcribing ({resolved})…", pct=55, status="working")
                entry = eng.dictate_from_wav(
                    wav_path, mode=resolved, active_window=active_win, auto_paste=auto_paste, duration_ms=dur_ms
                )

            final_text = str(entry.get("final_text") or "")
            if hud is not None:
                hud.show_result(
                    final_text,
                    mode=resolved,
                    target_window=active_win,
                    pasted=bool(entry.get("pasted")),
                )
            core.PROGRESS_BUS.emit("dictate", "done", final_text[:120], pct=100, status="done")
            try:
                from hark.core.telemetry import record_metric
                if dur_ms > 0:
                    record_metric("dictate_ms", float(dur_ms), meta={"mode": resolved})
            except Exception:
                pass
            return {"ok": True, "recording": False, "phase": "done", "mode": resolved, "entry": entry, "text": final_text}
        except Exception as exc:
            if hud is not None:
                hud.show_error(str(exc), mode=resolved)
            core.PROGRESS_BUS.emit("dictate", "error", str(exc)[:120], status="error")
            return {"ok": False, "recording": False, "phase": "error", "mode": resolved, "error": str(exc)}
        finally:
            if wav_path is not None:
                try:
                    wav_path.unlink(missing_ok=True)
                except OSError:
                    pass


def _transcribe_dictate_sync(core: Any, body: dict[str, Any]) -> dict[str, Any]:
    eng = core.get_dictate_engine()
    mode = str(body.get("mode") or "smart").strip().lower()
    if mode not in core.DICTATE_MODES:
        raise ValueError(f"Unsupported dictate mode '{mode}'. Valid: {sorted(core.DICTATE_MODES)}")
    active_win = str(body.get("active_window") or "").strip()
    auto_paste = bool(body.get("auto_paste", False))
    raw_text = body.get("text")
    audio_b64 = str(body.get("audio_b64") or "").strip()

    if raw_text is not None and str(raw_text).strip():
        entry = eng.process_text(str(raw_text), mode=mode, active_window=active_win, auto_paste=auto_paste,
                                 restore_clipboard=bool(core.load_settings().get("dictate_restore_clipboard", True)))
        return {"ok": True, "entry": entry, "text": entry["final_text"]}
    if not audio_b64:
        raise ValueError("audio_b64 or text is required")

    try:
        raw_bytes = base64.b64decode(audio_b64, validate=True)
    except Exception:
        raise ValueError("audio_b64 is not valid base64") from None

    fd, tmp_name = tempfile.mkstemp(prefix="hark_upload_", suffix=".wav")
    os.close(fd)
    wav_path = Path(tmp_name)
    try:
        wav_path.write_bytes(raw_bytes)
        entry = eng.dictate_from_wav(wav_path, mode=mode, active_window=active_win, auto_paste=auto_paste)
        return {"ok": True, "entry": entry, "text": entry["final_text"]}
    finally:
        wav_path.unlink(missing_ok=True)


def _delete_dictate_term_sync(eng: Any, spoken: str) -> dict[str, Any]:
    key = str(spoken or "").strip()
    with eng.dictionary._lock:
        data = eng.dictionary.load()
        pmap = data.get("phonetic_map") or {}
        aliases = data.get("aliases") or {}
        removed = False
        if key in pmap:
            pmap.pop(key, None)
            removed = True
        if key in aliases:
            aliases.pop(key, None)
            removed = True
        if not removed:
            raise KeyError(f"No dictionary entry for '{key}'")
        data["phonetic_map"] = pmap
        data["aliases"] = aliases
        eng.dictionary.save(data)
        return data


def build_dictate_router(core_fn: Callable[[], Any]) -> Router:
    """Register `/dictate/*` endpoints on a standalone Router."""
    r = Router()

    @r.get("/dictate/status")
    async def get_dictate_status() -> dict[str, Any]:
        core = core_fn()
        eng = core.get_dictate_engine()
        settings = await asyncio.to_thread(core.load_settings)
        dct = await asyncio.to_thread(eng.dictionary.load)
        history = await asyncio.to_thread(eng.search_history, "", None, 200)
        hud = _dictate_hud()
        hud_snap = hud.snapshot() if hud is not None else {}
        hud_phase = str(hud_snap.get("phase") or "")
        is_rec = eng.recorder.is_recording or bool(_LIVE_DICTATE_SESSION is not None and _LIVE_DICTATE_SESSION.is_recording)
        phase = "recording" if is_rec else (hud_phase if hud_phase in ("transcribing", "done", "error") else "idle")
        return {
            "ok": True,
            "recording": is_rec,
            "phase": phase,
            "live_text": " ".join(p for p in (str(hud_snap.get("text") or ""), str(hud_snap.get("partial_text") or "")) if p).strip() if is_rec else "",
            "mode": core._DICTATE_MODE,
            "default_mode": str(settings.get("dictate_default_mode") or "smart"),
            "app_mode": str(settings.get("app_mode") or "assistant"),
            "modes": sorted(core.DICTATE_MODES),
            "hotkeys": {
                "dictate": str(settings.get("hotkey_dictate") or "alt+shift+d"),
                "translate": str(settings.get("hotkey_translate") or "alt+shift+t"),
            },
            "last_entry": history[0] if history else None,
            "history_count": len(history),
            "dictionary_count": len(dct.get("phonetic_map") or {}),
        }

    @r.post("/dictate/toggle")
    async def post_dictate_toggle(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        body = body if isinstance(body, dict) else {}
        core = core_fn()
        raw_mode = body.get("mode")
        mode = str(raw_mode).strip().lower() if raw_mode is not None and str(raw_mode).strip() else None
        auto_paste = bool(body.get("auto_paste", False))
        try:
            return await asyncio.to_thread(_toggle_dictate_sync, core, mode, auto_paste)
        except ValueError as exc:
            raise HttpError(400, str(exc)) from None

    @r.post("/dictate/transcribe")
    async def post_dictate_transcribe(body: dict[str, Any]) -> dict[str, Any]:
        body = body if isinstance(body, dict) else {}
        try:
            return await asyncio.to_thread(_transcribe_dictate_sync, core_fn(), body)
        except ValueError as exc:
            raise HttpError(400, str(exc)) from None
        except RuntimeError as exc:
            raise HttpError(502, str(exc)) from None

    @r.get("/dictate/history")
    async def get_dictate_history(q: str = "", mode: str = "", limit: int = 50) -> dict[str, Any]:
        eng = core_fn().get_dictate_engine()
        items = await asyncio.to_thread(eng.search_history, q, mode or None, max(1, min(int(limit), 200)))
        return {"ok": True, "items": items}

    @r.get("/dictate/dictionary")
    async def get_dictate_dictionary() -> dict[str, Any]:
        eng = core_fn().get_dictate_engine()
        data = await asyncio.to_thread(eng.dictionary.load)
        return {"ok": True, **data}

    @r.post("/dictate/dictionary")
    async def post_dictate_dictionary(body: dict[str, Any]) -> dict[str, Any]:
        body = body if isinstance(body, dict) else {}
        spoken = str(body.get("spoken") or "").strip()
        canonical = str(body.get("canonical") or "").strip()
        if not spoken or not canonical:
            raise HttpError(400, "spoken and canonical are required")
        eng = core_fn().get_dictate_engine()
        data = await asyncio.to_thread(eng.dictionary.add_term, spoken, canonical)
        return {"ok": True, "dictionary": data}

    @r.delete("/dictate/dictionary/{spoken}")
    async def delete_dictate_dictionary(spoken: str) -> dict[str, Any]:
        eng = core_fn().get_dictate_engine()
        try:
            data = await asyncio.to_thread(_delete_dictate_term_sync, eng, spoken)
        except KeyError as exc:
            raise HttpError(404, str(exc)) from None
        return {"ok": True, "removed": spoken, "dictionary": data}

    return r
