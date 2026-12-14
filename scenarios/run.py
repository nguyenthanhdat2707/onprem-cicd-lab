#!/usr/bin/env python3
"""Run lab scenarios S02, S05, S06 and store evidence. Never changes controls.

The operator puts the cluster into the baseline or hardened state; this script
checks that state, probes, records, and removes only the pods it created.
"""

import argparse
import datetime
import hashlib
import json
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
LAB_API = "https://10.20.0.15:6443"
POLICY = "verify-demo-images"
RULE = "Lab shell in demo-app"


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def sh(cmd, stdin=None):
    return subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=180)


class Kube:
    def __init__(self, context):
        self.base = ["kubectl", "--context", context]
        server = self.must("config", "view", "--minify", "-o",
                           "jsonpath={.clusters[0].cluster.server}")
        if server != LAB_API:
            sys.exit(f"refusing: context {context} points to {server}, not the lab {LAB_API}")

    def run(self, *args, stdin=None):
        return sh(self.base + list(args), stdin)

    def must(self, *args, stdin=None):
        result = self.run(*args, stdin=stdin)
        if result.returncode != 0:
            sys.exit(f"kubectl {' '.join(args)} failed: {result.stderr.strip()}")
        return result.stdout.strip()

    def pod(self, app):
        items = json.loads(self.must("-n", "demo-app", "get", "pods", "-l", f"app={app}",
                                     "-o", "json"))["items"]
        if len(items) != 1:
            sys.exit(f"expected exactly one {app} pod, found {len(items)}")
        meta = items[0]["metadata"]
        return meta["name"], meta["uid"]


PROBE = """
import sys, urllib.request
try:
    with urllib.request.urlopen(sys.argv[1], timeout=4) as r:
        print("ok", r.status)
except Exception as e:
    print("fail", type(e).__name__, e)
"""


def probe(kube, pod, url):
    result = kube.run("-n", "demo-app", "exec", pod, "--", "python", "-c", PROBE, url)
    output = result.stdout.strip()
    return {"url": url, "time": now().isoformat(), "exec_rc": result.returncode,
            "output": output, "reachable": output.startswith("ok 200")}


def legitimate(kube):
    pod, _ = kube.pod("frontend")
    return probe(kube, pod, "http://127.0.0.1:8080/")


def require_state(mode, present, control):
    if present != (mode == "hardened"):
        state = "present" if present else "absent"
        sys.exit(f"mode={mode} but {control} is {state}; fix the cluster state first")


def s05(kube, args):
    policies = json.loads(kube.must("-n", "demo-app", "get", "networkpolicy", "-o", "json"))["items"]
    require_state(args.mode, bool(policies), "NetworkPolicy in demo-app")
    pod, uid = kube.pod("frontend")
    api = probe(kube, pod, "http://api:8080/message")
    decoy = probe(kube, pod, "http://decoy.demo-decoy:8080/")
    want_decoy = args.mode == "baseline"
    met = api["reachable"] and decoy["exec_rc"] == 0 and decoy["reachable"] == want_decoy
    return met, {"api": api, "decoy": decoy}, {"pod_uid": uid, "control": [p["spec"] for p in policies]}


def test_pod(name, image):
    return json.dumps({
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": name, "namespace": "demo-app", "labels": {"app": "s02-test"}},
        "spec": {
            "automountServiceAccountToken": False,
            "restartPolicy": "Never",
            "imagePullSecrets": [{"name": "gitlab-registry"}],
            "securityContext": {"runAsNonRoot": True, "runAsUser": 10001,
                                "seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [{"name": "app", "image": image,
                            "securityContext": {"allowPrivilegeEscalation": False,
                                                "capabilities": {"drop": ["ALL"]}}}],
        },
    })


def s02(kube, args):
    if not args.unsigned or not args.signed:
        sys.exit("S02 needs --unsigned and --signed image digests")
    for image in (args.unsigned, args.signed):
        if "@sha256:" not in image:
            sys.exit(f"not a digest reference: {image}")
    found = kube.run("get", "imagevalidatingpolicy", POLICY, "-o", "json")
    if found.returncode != 0 and "NotFound" not in found.stderr and "doesn't have a resource type" not in found.stderr:
        sys.exit(f"cannot determine policy state: {found.stderr.strip()}")
    require_state(args.mode, found.returncode == 0, f"ImageValidatingPolicy {POLICY}")
    observations = {}
    for label, image in (("unsigned", args.unsigned), ("signed", args.signed)):
        name = f"s02-{label}-{args.run_id}".lower()
        result = kube.run("create", "-f", "-", stdin=test_pod(name, image))
        entry = {"image": image, "time": now().isoformat(), "admitted": result.returncode == 0,
                 "response": (result.stdout + result.stderr).strip()}
        if entry["admitted"]:
            ready = kube.run("-n", "demo-app", "wait", "--for=condition=Ready",
                             f"pod/{name}", "--timeout=90s")
            entry["ready"] = ready.returncode == 0
            kube.must("-n", "demo-app", "delete", "pod", name, "--wait=true")
        observations[label] = entry
    unsigned, signed = observations["unsigned"], observations["signed"]
    if args.mode == "baseline":
        unsigned_ok = unsigned["admitted"] and unsigned["ready"]
    else:
        # A rejection only counts when our policy is the stated reason.
        unsigned_ok = not unsigned["admitted"] and "image signature verification failed" in unsigned["response"]
    met = unsigned_ok and signed["admitted"] and signed["ready"]
    control = json.loads(found.stdout)["spec"] if found.returncode == 0 else None
    return met, observations, {"control": control}


def alerts_since(kube, start, pod):
    result = kube.run("-n", "falco", "logs", "-l", "app.kubernetes.io/name=falco",
                      "-c", "falco", "--tail=-1", f"--since-time={start.strftime('%Y-%m-%dT%H:%M:%SZ')}")
    if result.returncode != 0:
        sys.exit(f"cannot read Falco logs: {result.stderr.strip()}")
    events = []
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("rule") == RULE and event.get("output_fields", {}).get("k8s.pod.name") == pod:
            events.append(event)
    return events


def s06(kube, args):
    sensor = kube.run("-n", "falco", "get", "daemonset", "falco", "-o", "json")
    if sensor.returncode != 0 and "NotFound" not in sensor.stderr:
        sys.exit(f"cannot determine sensor state: {sensor.stderr.strip()}")
    installed = sensor.returncode == 0
    require_state(args.mode, installed, "Falco DaemonSet")
    pod, uid = kube.pod("frontend")

    benign = None
    if installed:
        start = now()
        time.sleep(2)
        probe(kube, pod, "http://api:8080/message")
        time.sleep(10)
        benign = len(alerts_since(kube, start, pod))

    start = now()
    time.sleep(2)
    trigger = now()
    shell = kube.run("-n", "demo-app", "exec", pod, "--", "sh", "-c", "id")
    observations = {"trigger_time": trigger.isoformat(), "shell_rc": shell.returncode,
                    "benign_probe_alerts": benign, "alerts": [], "latency_seconds": None}
    if installed:
        time.sleep(15)
        events = alerts_since(kube, start, pod)
        observations["alerts"] = events
        if events:
            stamp = events[0]["time"][:26].rstrip("Z")  # trim nanoseconds
            seen = datetime.datetime.fromisoformat(stamp).replace(tzinfo=datetime.timezone.utc)
            observations["latency_seconds"] = (seen - trigger).total_seconds()
    ran = shell.returncode == 0
    met = ran and (bool(observations["alerts"]) and benign == 0 if installed else True)
    return met, observations, {"pod_uid": uid}


def write(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def run_scenario(args):
    kube = Kube(args.context)
    out = ROOT / "evidence" / args.scenario / args.run_id
    if out.exists():
        sys.exit(f"{out} exists; use a new --run-id")
    started = now()
    met, observations, extra = {"S02": s02, "S05": s05, "S06": s06}[args.scenario](kube, args)
    healthy = legitimate(kube)
    images = json.loads(kube.must("-n", "demo-app", "get", "pods", "-o", "json"))["items"]
    out.mkdir(parents=True)
    write(out / "metadata.json", {
        "scenario": args.scenario, "mode": args.mode, "run_id": args.run_id,
        "started_utc": started.isoformat(),
        "commit": sh(["git", "-C", str(ROOT), "rev-parse", "HEAD"]).stdout.strip(),
        "dirty_tree": bool(sh(["git", "-C", str(ROOT), "status", "--porcelain"]).stdout.strip()),
        "script_sha256": hashlib.sha256(pathlib.Path(__file__).read_bytes()).hexdigest(),
        "images": sorted({c["image"] for p in images for c in p["spec"]["containers"]}),
        "versions": json.loads(kube.must("version", "-o", "json")),
        **extra,
    })
    write(out / "observations.json", observations)
    write(out / "legitimate.json", healthy)
    verdict = "as expected" if met and healthy["reachable"] else "NOT as expected"
    (out / "summary.md").write_text(
        f"# {args.scenario} {args.mode} {args.run_id}\n\n"
        f"- Scenario expectation met: {met}\n"
        f"- Legitimate path healthy: {healthy['reachable']}\n"
        f"- Result: {verdict}\n")
    print(f"{verdict}: {out}")
    return 0 if verdict == "as expected" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    policy = sub.add_parser("render-policy")
    policy.add_argument("--public-key", required=True)
    workloads = sub.add_parser("render-workloads")
    workloads.add_argument("--image", required=True)
    run = sub.add_parser("run")
    run.add_argument("scenario", choices=["S02", "S05", "S06"])
    run.add_argument("--mode", required=True, choices=["baseline", "hardened"])
    run.add_argument("--run-id", required=True)
    run.add_argument("--context", required=True)
    run.add_argument("--unsigned")
    run.add_argument("--signed")
    args = parser.parse_args()
    if args.command == "render-policy":
        key = pathlib.Path(args.public_key).read_text().strip()
        if "BEGIN PUBLIC KEY" not in key or "PRIVATE" in key:
            sys.exit("expected a PEM public key")
        block = "\n".join(" " * 12 + line for line in key.splitlines())
        template = (ROOT / "security/verify-images.yaml.tpl").read_text()
        print(template.replace("__COSIGN_PUBLIC_KEY__", block))
    elif args.command == "render-workloads":
        if "@sha256:" not in args.image:
            sys.exit("use a digest reference")
        print((ROOT / "scenarios/workloads.yaml.tpl").read_text().replace("__IMAGE__", args.image))
    else:
        return run_scenario(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
