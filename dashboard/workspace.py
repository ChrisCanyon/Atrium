"""One replaceable HTML canvas for the current operator task.

Only the local operator CLI writes this file. The dashboard exposes a read-only,
sandboxed rendering. There is no history, model configuration, or job schema.
"""

import hashlib
import os
from pathlib import Path
import tempfile


DOCUMENT = Path(__file__).resolve().parents[1] / "state/dashboard-workspace.html"
MAX_BYTES = 8 * 1024 * 1024
CONTENT_POLICY = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:; connect-src 'none'; object-src 'none'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'self'; sandbox allow-scripts"
)


def content():
    try:
        with DOCUMENT.open("rb") as source:
            body = source.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return b"<!doctype html><title>Agent workspace</title><p>No workspace published yet.</p>"
    if len(body) > MAX_BYTES:
        raise ValueError("Workspace HTML exceeds 8 MiB")
    return body


def status():
    try:
        modified = DOCUMENT.stat().st_mtime
    except FileNotFoundError:
        return {"available": False, "revision": None, "updated_at": None}
    body = content()
    return {"available": True, "revision": hashlib.sha256(body).hexdigest(),
            "updated_at": modified, "bytes": len(body)}


def render():
    """Keep the reader's scroll position when the parent refreshes this frame."""
    bridge = b"""<script>
(() => {
  const revision = new URLSearchParams(location.search).get('v');
  const send = type => parent.postMessage({type, revision, x:scrollX, y:scrollY}, '*');
  addEventListener('scroll', () => send('workspace-scroll'), {passive:true});
  addEventListener('message', event => {
    if (event.source === parent && event.data?.type === 'workspace-restore') {
      scrollTo(Number(event.data.x) || 0, Number(event.data.y) || 0);
    }
  });
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => send('workspace-ready'), {once:true});
  } else {
    send('workspace-ready');
  }
})();
</script>"""
    return content() + bridge


def publish(html):
    body = html.encode("utf-8")
    if len(body) > MAX_BYTES:
        raise ValueError("Workspace HTML exceeds 8 MiB; embed smaller images or plots")
    if DOCUMENT.exists() and DOCUMENT.read_bytes() == body:
        return status()
    DOCUMENT.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=DOCUMENT.parent, prefix="workspace-", suffix=".tmp", delete=False) as target:
            temporary = Path(target.name)
            target.write(body)
        os.replace(temporary, DOCUMENT)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return status()


def clear():
    DOCUMENT.unlink(missing_ok=True)
    return status()
