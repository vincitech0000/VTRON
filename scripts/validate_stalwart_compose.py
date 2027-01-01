#!/usr/bin/env python3
"""Guard the bundled Stalwart mail service and its production network boundary."""
from pathlib import Path
import re
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
errors: list[str] = []


def fail(message: str) -> None:
    errors.append(message)


def read_yaml(path: Path):
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        fail(f"{path.name}: YAML parse failed ({type(exc).__name__})")
        return {}


production = read_yaml(ROOT / "docker-compose.production.yml")
services = production.get("services", {}) if isinstance(production, dict) else {}
stalwart = services.get("stalwart", {})
caddy = services.get("caddy", {})
api = services.get("api", {})
sync_worker = services.get("email-inbox-sync-worker", {})

if stalwart.get("image") != "stalwartlabs/stalwart:v1":
    fail("production Compose must use the official stalwartlabs/stalwart:v1 image")
if stalwart.get("environment", {}).get("STALWART_PUBLIC_URL") != "https://${STALWART_MAIL_HOST:?Set STALWART_MAIL_HOST}":
    fail("Stalwart public URL must be HTTPS and bound to STALWART_MAIL_HOST")
if stalwart.get("environment", {}).get("STALWART_HOSTNAME") != "${STALWART_MAIL_HOST:?Set STALWART_MAIL_HOST}":
    fail("Stalwart hostname must match STALWART_MAIL_HOST")

ports = [str(item) for item in stalwart.get("ports", [])]
for required in ("25:25", "465:465", "993:993"):
    if required not in ports:
        fail(f"Stalwart production ports must include {required}")
setup_ports = [item for item in ports if item.endswith(":8080")]
if len(setup_ports) != 1 or not setup_ports[0].startswith("127.0.0.1:"):
    fail("Stalwart setup HTTP listener must be published on host loopback only")
if any(item.endswith(":443") for item in ports):
    fail("Stalwart HTTPS must remain internal; Caddy owns public host port 443")
if any(item in ports for item in ("995:995", "4190:4190")):
    fail("POP3 and ManageSieve must not be published by default")

mail_volumes = set(stalwart.get("volumes", []))
for required in ("stalwart_etc:/etc/stalwart", "stalwart_data:/var/lib/stalwart"):
    if required not in mail_volumes:
        fail(f"Stalwart must persist {required}")
declared_volumes = production.get("volumes", {})
for required in ("stalwart_etc", "stalwart_data"):
    if required not in declared_volumes:
        fail(f"production Compose must declare named volume {required}")

if "no-new-privileges:true" not in caddy.get("security_opt", []):
    fail("Caddy must retain no-new-privileges")
if "stalwart" not in caddy.get("depends_on", {}):
    fail("Caddy must start after the Stalwart service")
if caddy.get("environment", {}).get("STALWART_MAIL_HOST") != "${STALWART_MAIL_HOST:?Set STALWART_MAIL_HOST}":
    fail("Caddy must receive the mail hostname from Compose")
if stalwart.get("networks", {}).get("vytron", {}).get("aliases") != ["${STALWART_MAIL_HOST:?Set STALWART_MAIL_HOST}"]:
    fail("Stalwart must have a private Docker DNS alias matching STALWART_MAIL_HOST")
if "vytron" not in api.get("networks", []) or "vytron" not in sync_worker.get("networks", []):
    fail("VYTRON API and email sync worker must share the private vytron network")

caddyfile = (ROOT / "ops" / "Caddyfile").read_text(encoding="utf-8")
if "{$STALWART_MAIL_HOST}" not in caddyfile or "reverse_proxy https://stalwart:443" not in caddyfile or "tls_server_name {$STALWART_MAIL_HOST}" not in caddyfile:
    fail("Caddy must reverse-proxy to Stalwart HTTPS/443 with hostname verification")

example = (ROOT / ".env.production.example").read_text(encoding="utf-8")
smtp_host = re.search(r"(?m)^SMTP_HOST=(.+)$", example)
jmap_url = re.search(r"(?m)^STALWART_API_URL=(.+)$", example)
if not smtp_host or not jmap_url:
    fail(".env.production.example must define SMTP_HOST and STALWART_API_URL")
elif smtp_host.group(1).strip() != "mail.example.com" or jmap_url.group(1).strip() != "https://mail.example.com":
    fail("SMTP_HOST and STALWART_API_URL example values must use the same mail hostname")

dev = read_yaml(ROOT / "docker-compose.yml")
dev_stalwart = dev.get("services", {}).get("stalwart", {}) if isinstance(dev, dict) else {}
if "mail" not in dev_stalwart.get("profiles", []):
    fail("development Stalwart must remain behind the optional mail profile")

if errors:
    print("\n".join(f"FAIL: {item}" for item in errors))
    sys.exit(1)
print("PASS: bundled Stalwart ports, TLS hostname, private network alias, persistent volumes, setup listener and Caddy route validated.")
