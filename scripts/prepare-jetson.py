"""Check a Jetson context. Only --connect can create missing resources."""
import argparse
import base64
import getpass
import json
from pathlib import Path
import subprocess
import sys
import warnings

FLUX = "flux-system"
APP = "app-sample-orders"
SOURCE = "application-gitops"
SYNC = "application-releases-local"
GIT = "gitrepositories.source.toolkit.fluxcd.io"
KS = "kustomizations.kustomize.toolkit.fluxcd.io"
HR = "helmreleases.helm.toolkit.fluxcd.io"
BOOTSTRAP = Path(__file__).resolve().parents[1] / "bootstrap" / "local.yaml"
URL = "https://github.com/BrettOJ/application-gitops.git"


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def kubectl(context):
    def run(*args, payload=None):
        cmd = ["kubectl", "--context", context, "--request-timeout=150s", *args]
        data = json.dumps(payload) if isinstance(payload, dict) else payload
        result = subprocess.run(cmd, input=data, capture_output=True, text=True, timeout=170)
        # Admission errors can echo Secret data. Never relay a submitted document.
        if result.returncode:
            detail = "Check permissions and resource conflicts." if data else result.stderr.strip()
            raise RuntimeError("kubectl " + " ".join(args) + " failed. " + detail)
        return result.stdout.strip()
    return run


def read(k, resource, name, ns=None):
    scope = ["-n", ns] if ns else []
    return json.loads(k("get", resource, name, *scope, "--ignore-not-found", "-o", "json") or "null")


def preflight(k):
    nodes = json.loads(k("get", "nodes", "-l", "kubernetes.io/os=linux,kubernetes.io/arch=arm64",
                         "-o", "json"))["items"]
    ready = [n["metadata"]["name"] for n in nodes
             if not n.get("spec", {}).get("unschedulable")
             and not any(t["effect"] in ("NoSchedule", "NoExecute") for t in n.get("spec", {}).get("taints", []))
             and any(c["type"] == "Ready" and c["status"] == "True"
                     for c in n.get("status", {}).get("conditions", []))]
    require(ready, "No ready Linux ARM64 node is schedulable by this sample.")
    print("Ready Linux ARM64 nodes:", ", ".join(ready))
    for name, version in [(GIT, "v1"), (KS, "v1"), (HR, "v2")]:
        crd = read(k, "crd", name)
        require(crd and any(v["name"] == version and v["served"] for v in crd["spec"]["versions"]),
                "Flux must serve " + name + " " + version)
    for name in ("source-controller", "kustomize-controller", "helm-controller"):
        deployment = read(k, "deployment", name, FLUX)
        require(deployment and deployment.get("status", {}).get("availableReplicas", 0) > 0,
                "Flux deployment unavailable in flux-system: " + name)
    source = read(k, GIT, SOURCE, FLUX)
    sync = read(k, KS, SYNC, FLUX)
    # An existing sync might begin reconciling as soon as its missing source appears.
    for item in json.loads(k("get", KS, "-n", FLUX, "-o", "json"))["items"]:
        ref = item["spec"].get("sourceRef", {})
        if ref.get("kind") == "GitRepository" and ref.get("name") == SOURCE:
            require(item["metadata"]["name"] == SYNC and item["spec"].get("suspend") is True,
                    "Inspect other Flux consumers of this source before connecting.")
    if source:
        spec = source["spec"]
        require(spec["url"] == URL and spec.get("ref") == {"branch": "main"}
                and not spec.get("suspend") and spec.get("secretRef") in
                (None, {"name": "application-gitops-read"}), "Inspect the existing GitRepository first.")
    if sync:
        spec = sync["spec"]
        ref = spec.get("sourceRef", {})
        require(spec.get("suspend") is True and spec["path"] == "./clusters/local/apps"
                and ref.get("name") == SOURCE and ref.get("kind") == "GitRepository"
                and ref.get("namespace", FLUX) == FLUX, "The existing Kustomization is active or differs.")
    require(not read(k, HR, APP, FLUX), "An application HelmRelease already exists. Inspect it before proceeding.")
    print("Flux APIs and controllers available. Source:", "present" if source else "absent",
          "Local sync:", "suspended" if sync else "absent")
    return source, sync


def secret(k, ns, name, username, docker=False):
    existing = k("get", "secret", name, "-n", ns, "--ignore-not-found", "-o", "jsonpath={.type}")
    kind = "kubernetes.io/dockerconfigjson" if docker else "Opaque"
    if existing:
        require(existing == kind, "Inspect the type of " + name)
        return
    require(username and sys.stdin.isatty(), "Provision " + ns + "/" + name + " or supply the user in a terminal.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        token = getpass.getpass("Read-only token for " + name + ": ")
    require(token and not any(c.isspace() for c in token), "Invalid token input.")
    fields = {"username": username, "password": token}
    if docker:
        auth = base64.b64encode((username + ":" + token).encode()).decode()
        fields = {".dockerconfigjson": json.dumps({"auths": {"https://index.docker.io/v1/": {"auth": auth}}})}
    k("create", "-f", "-", payload={"apiVersion": "v1", "kind": "Secret", "type": kind,
      "metadata": {"name": name, "namespace": ns}, "stringData": fields})


def connect(k, args, source, sync):
    # Use the reviewed bootstrap, and refuse to create any active or cloud sync.
    docs = BOOTSTRAP.read_text(encoding="utf-8").split("\n---\n")
    repo, local = [json.loads(k("create", "--dry-run=client", "-f", "-", "-o", "json", payload=s))
                   for s in docs]
    for doc, kind, name in [(repo, "GitRepository", SOURCE), (local, "Kustomization", SYNC)]:
        require(doc["kind"] == kind and doc["metadata"]["name"] == name and
                doc["metadata"]["namespace"] == FLUX, "Unexpected bootstrap object.")
    require(repo["spec"]["url"] == URL and repo["spec"]["ref"] == {"branch": "main"}
            and repo["spec"]["secretRef"] == {"name": "application-gitops-read"}
            and local["spec"]["suspend"] is True and local["spec"]["path"] == "./clusters/local/apps"
            and local["spec"]["sourceRef"] == {"kind": "GitRepository", "name": SOURCE},
            "Check the local bootstrap. A suspended local sync is required.")
    if args.public:
        repo["spec"].pop("secretRef")
    if source:
        require(source["spec"].get("secretRef") == repo["spec"].get("secretRef"),
                "Existing Git credentials differ. No resources changed.")
    if not args.public:
        secret(k, FLUX, "application-gitops-read", args.github_user)
    if not source:
        k("create", "-f", "-", payload=repo)
    k("wait", "-n", FLUX, "--for=condition=Ready", GIT + "/" + SOURCE, "--timeout=120s")
    revision = read(k, GIT, SOURCE, FLUX)["status"]["artifact"]["revision"]
    require(revision.startswith("main@"), "Check the Git source revision.")
    print("Flux fetched", revision)
    if not sync:
        k("create", "-f", "-", payload=local)
    require(read(k, KS, SYNC, FLUX)["spec"].get("suspend") is True, "Inspect local sync immediately.")
    if not read(k, "namespace", APP):
        k("create", "namespace", APP)
    secret(k, APP, "registry-read", args.docker_user, docker=True)
    print("Local sync is suspended. Pull secret present. No HelmRelease created.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True, help="Exact Jetson kubectl context")
    parser.add_argument("--connect", action="store_true", help="Create missing resources, keep sync suspended")
    auth = parser.add_mutually_exclusive_group()
    auth.add_argument("--public", action="store_true", help="Anonymous HTTPS for this public Git repository")
    auth.add_argument("--github-user", help="User for the read-only Git token if no secret exists")
    parser.add_argument("--docker-user", help="User for the read-only Docker Hub token if no secret exists")
    args = parser.parse_args()
    require(args.context.strip() and not args.context.startswith("-"), "Choose an explicit context.")
    k = kubectl(args.context)
    print("Checking context", args.context)
    source, sync = preflight(k)
    if args.connect:
        connect(k, args, source, sync)
    else:
        print("Read-only preflight passed. No changes made.")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError, KeyError, EOFError,
            getpass.GetPassWarning) as error:
        sys.exit(str(error))
