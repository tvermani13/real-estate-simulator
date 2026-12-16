"""Exercise overlay activation and rollback with one disposable web session."""

from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]

# Remove the normal backend env file, persistent volume and fixed gateway port.
OVERRIDE = """
services:
  backend:
    env_file: !reset []
    volumes: !reset []
    tmpfs: !override
      - /data:size=32m,uid=10001,gid=10001,mode=0700
      - /tmp:size=128m,mode=1777
  gateway:
    ports: !override
      - "127.0.0.1::8080"
"""


def main():
    if not __debug__:
        raise RuntimeError("Rollback checks require Python assertions")
    project = "hearthline-rollback-" + secrets.token_hex(6)
    env = dict(os.environ, HEARTHLINE_VERSION=project, HEARTHLINE_REGISTRATION_ENABLED="true",
               HEARTHLINE_SESSION_COOKIE_SECURE="false", HEARTHLINE_TUNNEL_KEY_FILE="/dev/null",
               HEARTHLINE_TUNNEL_ID="tunnel_" + "2" * 32, HEARTHLINE_PORT="3080")
    with tempfile.TemporaryDirectory() as folder:
        override = Path(folder) / "test.yml"
        override.write_text(OVERRIDE)
        base = ["docker", "compose", "--env-file", "infra/.env.example", "-p", project,
                "-f", "infra/docker-compose.yml", "-f", str(override)]
        overlay = [*base, "-f", "infra/docker-compose.mcp.yml", "-f", "infra/docker-compose.mcp-test.yml"]

        def run(*args, capture=False, web=False):
            result = subprocess.run([*(base if web else overlay), *args], env=env, cwd=ROOT, check=True,
                                    text=True, stdout=subprocess.PIPE if capture else None)
            return result.stdout.strip() if capture else None

        def ids():
            return sorted(run("ps", "-q", "backend", "frontend", "gateway", capture=True).splitlines())

        def verify_web():
            assert ids() == original
            for path in ("/", "/api/ready", "/api/profile", "/api/auth/me"):
                with client.open(origin + path, timeout=10) as response:
                    assert response.status == 200
                    if path == "/api/ready":
                        assert json.load(response)["ok"]
                    if path == "/api/auth/me":
                        assert json.load(response)["user"]["id"] == owner
            for path in ("/mcp", "/api/mcp", "/.well-known/oauth-protected-resource"):
                try:
                    client.open(origin + path, timeout=10).close()
                except urllib.error.HTTPError as error:
                    assert error.code == 404
                else:
                    raise AssertionError("Unexpected MCP route on the web gateway")

        services = json.loads(run("config", "--format", "json", capture=True))["services"]
        assert not services["backend"].get("volumes") and not services["backend"].get("env_file")
        assert not services["mcp-tunnel"].get("secrets") and not services["mcp-tunnel"].get("environment")
        assert services["mcp-tunnel"]["command"][:2] == ["dev", "proxy"]
        assert not run("ps", "-aq", capture=True)
        try:
            run("up", "--build", "-d", "--wait", "--wait-timeout", "150", web=True)
            original = ids()
            assert len(original) == 3
            address = run("port", "gateway", "8080", capture=True)
            assert address.startswith("127.0.0.1:")
            origin = "http://" + address
            client = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                 urllib.request.HTTPCookieProcessor(CookieJar()))
            body = {"name": "Rollback test", "email": project + "@example.invalid",
                    "password": secrets.token_urlsafe(24)}
            request = urllib.request.Request(origin + "/api/auth/register", data=json.dumps(body).encode(),
                                             headers={"Content-Type": "application/json"})
            with client.open(request, timeout=10) as response:
                owner = json.load(response)["user"]["id"]
            verify_web()
            print("Baseline session and gateway passed", flush=True)
            run("up", "--build", "-d", "--wait", "--wait-timeout", "90", "mcp", "mcp-tunnel")
            verify_web()
            print("Session and gateway passed with overlay active", flush=True)
            run("stop", "mcp-tunnel", "mcp")
            run("rm", "-f", "mcp-tunnel", "mcp")
            assert not run("ps", "-aq", "mcp", "mcp-tunnel", capture=True)
            verify_web()
            print("Rollback passed with unchanged web containers and original session", flush=True)
        finally:
            run("down", "--timeout", "5")
            # Tags are specific to this test. Never prune shared images, caches or volumes.
            for tag in (f"hearthline-backend:{project}", f"hearthline-frontend:{project}",
                        f"{project}-mcp", f"{project}-mcp-tunnel"):
                if subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode == 0:
                    subprocess.run(["docker", "image", "rm", tag], check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
