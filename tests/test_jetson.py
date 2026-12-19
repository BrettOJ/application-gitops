"""Offline checks. No kubeconfig, network or real credentials required."""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / "scripts" / "prepare-jetson.py"
spec = importlib.util.spec_from_file_location("jetson", path)
j = importlib.util.module_from_spec(spec)
spec.loader.exec_module(j)


class Cluster:
    def __init__(self):
        self.calls = []
        self.writes = []
        self.source = {"kind": "GitRepository", "metadata": {"name": j.SOURCE, "namespace": j.FLUX},
                       "spec": {"url": j.URL, "ref": {"branch": "main"},
                                "secretRef": {"name": "application-gitops-read"}}}
        self.local = {"kind": "Kustomization", "metadata": {"name": j.SYNC, "namespace": j.FLUX},
                      "spec": {"path": "./clusters/local/apps", "suspend": True,
                               "sourceRef": {"kind": "GitRepository", "name": j.SOURCE}}}
        self.nodes = [{"metadata": {"name": "jetson-worker"}, "status": {
            "conditions": [{"type": "Ready", "status": "True"}]}}]
        self.objects = {}
        self.other = []

    def __call__(self, *cmd, payload=None):
        self.calls.append(cmd)
        if cmd[0] == "get":
            resource, name = cmd[1:3]
            if resource == "nodes":
                assert "kubernetes.io/os=linux,kubernetes.io/arch=arm64" in cmd
                return json.dumps({"items": self.nodes})
            if resource == "crd":
                return json.dumps({"spec": {"versions": [{"name": "v2" if name == j.HR else "v1",
                                                          "served": True}]}})
            if resource == "deployment":
                return '{"status":{"availableReplicas":1}}'
            if resource == j.KS and name == "-n":
                return json.dumps({"items": self.other})
            return self.objects.get((resource, name), "")
        if cmd[0] == "wait":
            return "Ready"
        assert cmd[0] == "create"
        if "--dry-run=client" in cmd:
            if "kind: Kustomization" in payload:
                assert "suspend: true" in payload and "path: ./clusters/local/apps" in payload
                return json.dumps(self.local)
            assert j.URL in payload
            return json.dumps(self.source)
        self.writes.append(payload or cmd)
        if cmd[1] == "namespace":
            self.objects[("namespace", j.APP)] = '{"kind":"Namespace"}'
        elif payload["kind"] == "Secret":
            self.objects[("secret", payload["metadata"]["name"])] = payload["type"]
        elif payload["kind"] == "GitRepository":
            payload["status"] = {"artifact": {"revision": "main@sha1:1234"}}
            self.objects[(j.GIT, j.SOURCE)] = json.dumps(payload)
        else:
            assert payload["kind"] == "Kustomization" and payload["spec"]["suspend"] is True
            self.objects[(j.KS, j.SYNC)] = json.dumps(payload)
        return ""


class JetsonTests(unittest.TestCase):
    def setUp(self):
        self.k = Cluster()
        self.args = argparse.Namespace(public=True, github_user=None, docker_user="demo")

    def test_read_only_by_default(self):
        self.assertEqual(j.preflight(self.k), (None, None))
        self.assertTrue(all(cmd[0] == "get" for cmd in self.k.calls))

    def test_missing_arm_or_tainted_node(self):
        self.k.nodes[0]["spec"] = {"taints": [{"effect": "NoSchedule"}]}
        with self.assertRaisesRegex(RuntimeError, "schedulable"):
            j.preflight(self.k)
        self.k.nodes = []
        with self.assertRaisesRegex(RuntimeError, "ARM64"):
            j.preflight(self.k)
        self.assertFalse(self.k.writes)

    def test_active_or_conflicting_sync_rejected(self):
        self.k.local["spec"]["suspend"] = False
        self.k.objects[(j.KS, j.SYNC)] = json.dumps(self.k.local)
        with self.assertRaisesRegex(RuntimeError, "active"):
            j.preflight(self.k)
        self.k.other = [self.k.local]
        with self.assertRaisesRegex(RuntimeError, "consumers"):
            j.preflight(self.k)
        self.assertFalse(self.k.writes)

    def test_no_wrong_source_or_active_bootstrap(self):
        self.k.source["spec"]["url"] += "-other"
        self.k.objects[(j.GIT, j.SOURCE)] = json.dumps(self.k.source)
        with self.assertRaisesRegex(RuntimeError, "GitRepository"):
            j.preflight(self.k)
        self.k.source["spec"]["url"] = j.URL
        self.k.local["spec"]["suspend"] = False
        with self.assertRaisesRegex(RuntimeError, "suspended local"):
            j.connect(self.k, self.args, None, None)
        self.assertFalse(self.k.writes)

    def test_public_connect_suspends_and_reuses(self):
        with patch.object(j.sys.stdin, "isatty", return_value=True), \
             patch.object(j.getpass, "getpass", return_value="fixture"):
            j.connect(self.k, self.args, *j.preflight(self.k))
        self.assertEqual(len(self.k.writes), 4)
        self.assertNotIn("secretRef", self.k.writes[0]["spec"])
        self.assertTrue(self.k.writes[1]["spec"]["suspend"])
        self.assertEqual(self.k.writes[-1]["metadata"], {"name": "registry-read", "namespace": j.APP})
        self.assertNotIn("fixture", str(self.k.calls))
        self.k.writes.clear()
        j.connect(self.k, self.args, *j.preflight(self.k))
        self.assertFalse(self.k.writes)

    def test_private_auth_uses_existing_secrets(self):
        self.args.public = False
        self.k.objects[("secret", "application-gitops-read")] = "Opaque"
        self.k.objects[("secret", "registry-read")] = "kubernetes.io/dockerconfigjson"
        j.connect(self.k, self.args, *j.preflight(self.k))
        self.assertEqual(self.k.writes[0]["spec"]["secretRef"]["name"], "application-gitops-read")
        self.assertEqual(len(self.k.writes), 3)

    def test_kubectl_context_and_secret_redaction(self):
        reply = subprocess.CompletedProcess([], 1, "", "sensitive-fixture")
        with patch.object(j.subprocess, "run", return_value=reply) as run:
            with self.assertRaises(RuntimeError) as e:
                j.kubectl("jetson")("create", "-f", "-", payload={"password": "sensitive-fixture"})
            self.assertNotIn("sensitive-fixture", str(e.exception))
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[:3], ["kubectl", "--context", "jetson"])
            self.assertNotIn("sensitive-fixture", str(cmd))
