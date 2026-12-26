"""Offline container acceptance checks. Run via stdin in Docker with --network=none."""
import asyncio
import importlib.util
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import main
from sb_runtime import Browser, BrowserFailure


async def check(folder):
    assert main.engine() == "seleniumbase"
    assert importlib.util.find_spec("playwright") is None
    cfg = dict(main.load_config(), sites=list(main.SITES), services=["likes"])
    jobs = main.jobs(cfg)
    with patch.dict(os.environ, AUTOTIK_PROXY_URL="invalid"):
        ctx = await main.launch(Browser, cfg, folder, test=True)
    try:
        one = ctx.pages[0]
        two = await ctx.new_page()
        await asyncio.gather(one.goto(jobs[0]["url"]), two.goto(jobs[1]["url"]))
        await asyncio.gather(main.read(one, jobs[0]), main.read(two, jobs[1]))
        for _ in range(30):
            states = await asyncio.gather(main.read(one, jobs[0]), main.read(two, jobs[1]))
            if all(state and state["seconds"] == 774 for state in states):
                break
            await asyncio.sleep(0.2)
        else:
            raise AssertionError("Missing countdown in concurrent tabs")
        await one.close()
        assert (await main.read(two, jobs[1]))["seconds"] == 774
        await two.close()
        assert len(ctx.pages) == 1 and ctx.pages[0].url == "about:blank"
        print("PASS tab isolation, countdown, last-tab replacement")
    finally:
        await ctx.close()

    # A loopback server on a closed port must produce a proxy error, not a DNS lookup.
    ctx = await Browser.launch(folder, False, False, {"server": "http://127.0.0.1:1"}, main.ad_domains())
    try:
        def verify():
            args = []
            for path in Path("/proc").glob("[0-9]*/cmdline"):
                try:
                    command = path.read_bytes().decode(errors="replace").split("\0")
                except (FileNotFoundError, PermissionError):
                    continue
                if "--proxy-server=http://127.0.0.1:1" in command:
                    args.extend(command)
            assert "--proxy-server=http://127.0.0.1:1" in args
            assert "--ignore-certificate-errors" not in args
            assert "--allow-running-insecure-content" not in args
        await ctx.call(verify)
        try:
            await ctx.pages[0].goto("https://offline.invalid/", timeout=5000)
        except BrowserFailure as exc:
            assert "127.0.0.1" not in str(exc)
        else:
            raise AssertionError("Unexpected navigation without proxy")
        print("PASS proxy flag, failed navigation, redaction, TLS flags")
    finally:
        await ctx.close()


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        asyncio.run(check(Path(tmp)))
