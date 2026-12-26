"""Dry-run the Mac deployment script against local command doubles only."""

import subprocess
import tempfile
import unittest
from pathlib import Path


class OverlaySelectionTests(unittest.TestCase):
    def test_release_preserves_overlay_set_without_enabling_absent_services(self):
        deploy = Path(__file__).resolve().parents[2] / "scripts/deploy_dgx.sh"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for command in ("ssh", "rsync"):
                stub = root / command
                stub.write_text(
                    '#!/bin/bash\necho "$*" >> "$TRACE"\n'
                    'if [[ "$*" == *"docker ps"* ]]; then echo "$ACTIVE"; fi\n'
                )
                stub.chmod(0o700)
            scenarios = [
                (False, "", False), (True, "", False),
                (True, "running running", True), (False, "running running", True),
                (True, "exited exited", False), (True, "running exited", False),
                (False, "paused running", False), (True, "running", False),
                (True, "running running test", False),
            ]
            for index, (market, states, tunnel) in enumerate(scenarios):
                trace = root / f"calls-{index}"
                files = "running backend docker-compose.yml" + (",docker-compose.markethub.yml" if market else "")
                # Old backend labels may still mention the removed MCP overlay after rollback.
                files += ",docker-compose.mcp.yml"
                labels = "/srv/infra/docker-compose.yml,/srv/infra/docker-compose.mcp.yml"
                if "test" in states:
                    labels += ",/srv/infra/docker-compose.mcp-test.yml"
                for state, service in zip(states.split(), ("mcp", "mcp-tunnel")):
                    files += f"\n{state} {service} {labels}"
                env = {"PATH": f"{directory}:/usr/bin:/bin", "TRACE": str(trace), "ACTIVE": files}
                subprocess.run(["/bin/bash", str(deploy)], env=env, check=True, capture_output=True)
                lines = trace.read_text().splitlines()
                self.assertIn('{{.State}}', lines[0])
                self.assertIn('.Label "com.docker.compose.project.config_files"', lines[0])
                compose = [line for line in lines if "docker compose --env-file" in line]
                self.assertEqual(len(compose), 4)
                for line in compose:
                    self.assertEqual("docker-compose.markethub.yml" in line, market)
                    self.assertEqual("docker-compose.mcp.yml" in line, tunnel)
                self.assertEqual(any("build backend frontend mcp mcp-tunnel" in line for line in compose), tunnel)

            # Platform overlay is preserved and mutually exclusive with markethub.
            trace = root / "calls-platform"
            files = "running backend docker-compose.yml,docker-compose.platform.yml"
            env = {"PATH": f"{directory}:/usr/bin:/bin", "TRACE": str(trace), "ACTIVE": files}
            subprocess.run(["/bin/bash", str(deploy)], env=env, check=True, capture_output=True)
            compose = [line for line in trace.read_text().splitlines() if "docker compose --env-file" in line]
            self.assertEqual(len(compose), 4)
            for line in compose:
                self.assertIn("docker-compose.platform.yml", line)
                self.assertNotIn("docker-compose.markethub.yml", line)
