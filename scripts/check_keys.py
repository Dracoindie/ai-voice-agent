"""Check every key in .env with a cheap, free API call (no audio, no tokens spent).

    python scripts/check_keys.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from shared.config import get_settings  # noqa: E402

OK, FAIL, SKIP = "OK", "FAIL", "SKIP"


async def check(name: str, coro) -> bool:
    try:
        detail = await coro
        print(f"  {OK:>4}  {name}{(' - ' + detail) if detail else ''}")
        return True
    except Exception as e:
        print(f"  {FAIL:>4}  {name} - {e}")
        return False


async def http_ok(client: httpx.AsyncClient, method: str, url: str, **kw) -> str:
    r = await client.request(method, url, **kw)
    if r.status_code in (401, 403):
        raise RuntimeError(f"key rejected ({r.status_code})")
    r.raise_for_status()
    return ""


async def livekit(s) -> str:
    from livekit import api

    lk = api.LiveKitAPI(s.livekit_url.replace("wss://", "https://"), s.livekit_api_key, s.livekit_api_secret)
    try:
        await lk.room.list_rooms(api.ListRoomsRequest())
    finally:
        await lk.aclose()
    return s.livekit_url


async def main() -> int:
    s = get_settings()
    print("Checking keys from .env\n")
    results = []
    async with httpx.AsyncClient(timeout=10) as c:
        if s.livekit_url and s.livekit_api_key and s.livekit_api_secret:
            results.append(await check("LiveKit", livekit(s)))
        else:
            print(f"  {FAIL:>4}  LiveKit - set LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET"); results.append(False)
        if s.deepgram_api_key:
            results.append(await check("Deepgram", http_ok(c, "GET", "https://api.deepgram.com/v1/projects",
                                                           headers={"Authorization": f"Token {s.deepgram_api_key}"})))
        else:
            print(f"  {FAIL:>4}  Deepgram - set DEEPGRAM_API_KEY"); results.append(False)
        if s.groq_api_key:
            async def groq() -> str:
                r = await c.get("https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {s.groq_api_key}"})
                if r.status_code in (401, 403):
                    raise RuntimeError("key rejected")
                r.raise_for_status()
                ids = {m["id"] for m in r.json().get("data", [])}
                wanted = [s.groq_model, s.groq_fallback_model]
                if s.llm_routing == "auto":
                    wanted.append(s.groq_fast_model)
                missing = [m for m in dict.fromkeys(wanted) if m and m not in ids]
                if missing:
                    chat = sorted(i for i in ids if not any(x in i for x in ("whisper", "guard", "orpheus", "tts")))
                    raise RuntimeError(
                        f"model(s) not available on Groq: {', '.join(missing)}. Available: {', '.join(chat) or 'none'}. "
                        "Remove GROQ_MODEL / GROQ_FAST_MODEL / GROQ_FALLBACK_MODEL from .env to use the defaults, "
                        "or set them to one of the available models"
                    )
                return ", ".join(dict.fromkeys(m for m in wanted if m))
            results.append(await check("Groq", groq()))
        else:
            print(f"  {FAIL:>4}  Groq - set GROQ_API_KEY"); results.append(False)
        tts_ok = []
        if s.cartesia_api_key:
            tts_ok.append(await check("Cartesia", http_ok(c, "GET", "https://api.cartesia.ai/voices?limit=1",
                headers={"X-API-Key": s.cartesia_api_key, "Authorization": f"Bearer {s.cartesia_api_key}", "Cartesia-Version": "2025-04-16"})))
        else:
            print(f"  {SKIP:>4}  Cartesia - no CARTESIA_API_KEY")
        if s.elevenlabs_api_key:
            # Optional backup voice: a bad key is a warning, not a failure.
            try:
                await http_ok(c, "GET", "https://api.elevenlabs.io/v1/user/subscription",
                              headers={"xi-api-key": s.elevenlabs_api_key})
                print(f"  {OK:>4}  ElevenLabs")
                tts_ok.append(True)
            except Exception as e:
                print(f"  {SKIP:>4}  ElevenLabs (optional) - {e}. Clear ELEVEN_API_KEY in .env if you don't use it")
        else:
            print(f"  {SKIP:>4}  ElevenLabs - no ELEVEN_API_KEY")
        if not tts_ok:
            print(f"  {FAIL:>4}  Text to speech - set CARTESIA_API_KEY or ELEVEN_API_KEY")
        results.append(any(tts_ok))
        try:
            r = await c.get(f"{s.api_base_url}/health")
            print(f"  {OK:>4}  Clinic API at {s.api_base_url}" if r.status_code == 200 else f"  {FAIL:>4}  Clinic API returned {r.status_code}")
        except Exception:
            print(f"  {SKIP:>4}  Clinic API not running yet at {s.api_base_url} (start it with the dev script)")
    print()
    if all(results):
        print("All set. Start everything with ./scripts/dev.sh (or scripts\\dev.ps1 on Windows).")
        return 0
    print("Fix the FAIL lines above in .env, then run this again.")
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
