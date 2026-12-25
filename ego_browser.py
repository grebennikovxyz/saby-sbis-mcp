"""Optional local ego lite transport for interactive accounting views."""
import asyncio
import base64
import json
import os
from pathlib import Path
import secrets
import shutil

from client import SabyError


LIMIT = 4 * 1024 * 1024


def interactive_browser():
    browser = os.getenv("SABY_BROWSER", "playwright").strip().lower()
    if browser not in ("playwright", "ego"):
        raise SabyError("В настройке SABY_BROWSER укажите playwright или ego.")
    return browser


def executable():
    name = "ego-browser.exe" if os.name == "nt" else "ego-browser"
    if os.name == "nt":
        local = Path.home() / ".local/share/ego/active_version_dir" / name
        if local.is_file():
            return str(local)
    # Never resolve an executable from the project's working directory.
    for directory in os.get_exec_path():
        if os.path.isabs(directory) and Path(directory).resolve() != Path.cwd():
            found = shutil.which(str(Path(directory) / name))
            if found:
                return found
    return None


async def run(binary, script, timeout):
    env = {k: v for k, v in os.environ.items()
           if k.upper() in {"PATH", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "TMPDIR",
                            "SYSTEMROOT", "WINDIR", "PROGRAMFILES", "PROGRAMDATA", "DISPLAY", "WAYLAND_DISPLAY",
                            "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "DBUS_SESSION_BUS_ADDRESS", "LANG"}}
    proc = await asyncio.create_subprocess_exec(
        binary, "nodejs", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        # ego lite writes console.log to stderr on Windows. Only parse the
        # marked response from the combined stream, never forward diagnostics.
        stderr=asyncio.subprocess.STDOUT, env=env,
    )
    try:
        async with asyncio.timeout(timeout):
            proc.stdin.write(script.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()
            output = bytearray()
            while chunk := await proc.stdout.read(65536):
                output.extend(chunk)
                if len(output) > LIMIT:
                    raise ValueError()
            code = await proc.wait()
            if b"user_control" in output:
                raise SabyError("Управление в ego у вас. Завершите действие в браузере и вернитесь в чат.")
            if code != 0:
                raise ValueError()
            return bytes(output)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.stdout.read()
            await proc.wait()


async def read(url, ready, script, query):
    """Only callers in this package supply the URL, selector and JS reader."""
    binary = executable()
    if not binary:
        raise SabyError("Не найден ego-browser. Установите ego lite или выберите Playwright в настройке SABY_BROWSER.")
    token = secrets.token_hex(12)
    name = "Saby " + token
    marker = "SABY_" + token + ":"
    # No shell, file or command-line arguments containing user data.
    data = json.dumps({"url": url, "ready": ready, "query": query}, ensure_ascii=False).encode()
    payload = base64.b64encode(data).decode()
    source = f"""
const reader = (
{script}
);
const input = JSON.parse(Buffer.from("{payload}", "base64").toString("utf8"));
const task = await createTaskSpace("{name}");
const page = task.page("p1");
// Scoped to this round and this origin. Reading the grid needs neither permission.
const {{targetInfo}} = await page.cdp("Target.getTargetInfo");
for (const name of ["notifications", "local-network-access"]) {{
    try {{
        await page.cdp("Browser.setPermission", {{
            permission: {{name}}, setting: "denied", origin: new URL(input.url).origin,
            browserContextId: targetInfo.browserContextId
        }});
    }} catch (error) {{
        if (!String(error).includes("Invalid PermissionDescriptor")) throw error;
    }}
}}
await page.goto(input.url);
await page.waitForFunction(({{url, ready}}) =>
    location.origin + location.pathname.replace(/\\/+$/, "") === url &&
    !!document.querySelector(ready), {{url: input.url, ready: input.ready}}, {{timeout: 30000}});
await page.snapshot();
const result = await page.evaluate(reader, input.query);
console.log("{marker}" + Buffer.from(JSON.stringify(result)).toString("base64"));
"""
    try:
        output = await run(binary, source, 95)
        lines = [line for line in output.splitlines() if line.startswith(marker.encode())]
        if len(lines) != 1:
            raise ValueError()
        result = json.loads(base64.b64decode(lines[0][len(marker):], validate=True))
        if not isinstance(result, (dict, list)):
            raise ValueError()
        await run(binary, f'const task = await useTaskSpace("{name}"); await task.finish({{keep: []}});', 20)
        return result
    except (ValueError, OSError, asyncio.TimeoutError):
        raise SabyError("Не удалось прочитать страницу в ego lite. Проверьте вход в Saby, доступ к разделу и окно ego.") from None
