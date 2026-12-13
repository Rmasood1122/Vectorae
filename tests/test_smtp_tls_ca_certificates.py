"""GAP-OUT-25 — the production image had no CA trust store, so every custom
SMTP "Test" (and every real send) failed TLS verification for every provider.

app/services/smtp_channel.py's health_check() and send() call raw smtplib +
ssl.create_default_context() with no cafile/capath of their own, which falls
back to OpenSSL's OS default trust store (/etc/ssl/certs). The Dockerfile's
`production` stage apt-get-installed only curl, the WeasyPrint/Pango packages
and fonts-dejavu-core -- never ca-certificates -- so that directory was empty
in the shipped image. Without it, ssl.create_default_context() loads zero
trusted root certificates, which fails the handshake against ANY real mail
server (Outlook, Namecheap Private Email, Gmail, Zoho, Yahoo -- every
provider, not one misconfigured account), with a certificate-verification
error. health_check()'s broad `except Exception` swallows that specific error
and returns the generic "SMTP connection failed -- check host, port,
credentials and TLS setting", which reads like a configuration mistake and is
not one.

Unlike this, the rest of the app's outbound HTTPS (httpx / requests, used for
Anthropic, Hunter, Apollo, Gmail, Microsoft Graph) keeps working regardless,
because those libraries bundle their own certifi CA bundle instead of reading
the OS trust store -- which is exactly why only SMTP/IMAP (smtplib, and
smtp_inbox.py's IMAP reader, both raw ssl.create_default_context() callers)
were affected while the rest of the product looked healthy.

Reproduced directly: a context built the same way smtp_channel.py builds one,
with the OS trust store paths pointed at something empty (simulating a
container where ca-certificates was never installed), loads zero CA certs --
confirmed by running the exact code path in this suite.
"""

from __future__ import annotations

import os
import re
import ssl
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _production_stage_text() -> str:
    """The Dockerfile's `production` stage only -- not the throwaway
    native-builder stage, which has always installed ca-certificates for its
    own curl/rustup use and would false-pass a check that is not stage-scoped.
    """
    dockerfile = (REPO / "Dockerfile").read_text(encoding="utf-8")
    match = re.search(r"FROM \S+ AS production\b(.*)", dockerfile, re.DOTALL)
    assert match, "Dockerfile has no `FROM ... AS production` stage"
    return match.group(1)


def _production_apt_install_block() -> str:
    stage = _production_stage_text()
    match = re.search(
        r"apt-get install -y --no-install-recommends\s*(.*?)&&\s*rm -rf /var/lib/apt/lists/\*",
        stage, re.DOTALL,
    )
    assert match, "no apt-get install block found in the production stage"
    return match.group(1)


def test_the_production_image_installs_ca_certificates():
    """The regression this file exists to catch: ca-certificates must be
    installed in the `production` stage itself, not only in native-builder."""
    assert "ca-certificates" in _production_apt_install_block()


def test_ca_certificates_is_not_only_in_the_native_builder_stage():
    """A check that is not stage-scoped would have passed on the broken
    Dockerfile too, since native-builder has always had it."""
    dockerfile = (REPO / "Dockerfile").read_text(encoding="utf-8")
    native_builder_end = dockerfile.index("FROM ")  # first FROM = native-builder start
    production_start = dockerfile.index("FROM ", dockerfile.index("AS production") - 40)
    assert "ca-certificates" in dockerfile[native_builder_end:production_start], (
        "sanity check: native-builder should still install it for its own use"
    )
    assert "ca-certificates" in _production_apt_install_block()


def test_a_missing_os_trust_store_loads_zero_ca_certs(tmp_path_factory):
    """Proves the mechanism, independent of Docker or network access: the
    exact call smtp_channel.py makes (ssl.create_default_context() with no
    cafile/capath) loads zero certificates when the OS default trust-store
    paths point at nothing -- the state a container with no ca-certificates
    package is actually in. This is what turns every provider's legitimate
    certificate into an unverifiable one, not a per-account misconfiguration.
    """
    script = (
        "import ssl\n"
        "ctx = ssl.create_default_context()\n"
        "print(len(ctx.get_ca_certs()))\n"
    )
    empty_dir = tmp_path_factory.mktemp("empty_ca_dir")
    empty_file = empty_dir / "empty_ca_bundle.pem"
    empty_file.write_text("")
    env = dict(os.environ)
    env["SSL_CERT_DIR"] = str(empty_dir)
    env["SSL_CERT_FILE"] = str(empty_file)
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert int(result.stdout.strip()) == 0, (
        "expected zero CA certs with no OS trust store on the search path"
    )


def test_smtp_channel_relies_on_the_os_trust_store_not_certifi():
    """Pins the premise the fix depends on: smtp_channel.py must keep calling
    ssl.create_default_context() with no explicit cafile, so the Dockerfile
    fix (installing ca-certificates) is what actually fixes it. If this ever
    changes to pass an explicit certifi-backed cafile instead, this test
    should be revisited rather than silently going stale."""
    source = (REPO / "app" / "services" / "smtp_channel.py").read_text(encoding="utf-8")
    assert "ssl.create_default_context()" in source
    assert "certifi" not in source
