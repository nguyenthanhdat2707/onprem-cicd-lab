#!/usr/bin/env python3
"""Save recent pipelines and job logs to evidence/gitlab/ (read_api only).

Reads GITLAB_TOKEN from the environment and never prints or stores it.
"""

import json
import os
import pathlib
import ssl
import sys
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE = "https://10.20.0.10/api/v4/projects/root%2Fcicd-lab"
CA = pathlib.Path.home() / "homelab-pki/lab-ca.crt"
JOBS = {"secret-scan", "build-scan-sbom-publish", "sign-image-and-sbom"}


def main():
    token = os.environ.get("GITLAB_TOKEN")
    if not token:
        sys.exit("GITLAB_TOKEN is not set in this shell")
    context = ssl.create_default_context(cafile=str(CA))

    def get(path):
        request = urllib.request.Request(BASE + path, headers={"PRIVATE-TOKEN": token})
        with urllib.request.urlopen(request, context=context, timeout=20) as response:
            return response.read()

    out = ROOT / "evidence" / "gitlab"
    out.mkdir(parents=True, exist_ok=True)
    pipelines = json.loads(get("/pipelines?per_page=10"))
    for pipeline in pipelines:
        jobs = json.loads(get(f"/pipelines/{pipeline['id']}/jobs?per_page=50"))
        pipeline["jobs"] = [{k: j[k] for k in ("id", "name", "status", "web_url")} for j in jobs]
        print(pipeline["id"], pipeline["status"], pipeline["ref"])
        for job in jobs:
            print("   ", job["id"], job["name"], job["status"])
            if job["name"] in JOBS and job["status"] in ("success", "failed"):
                log = get(f"/jobs/{job['id']}/trace").decode("utf-8", "replace")
                (out / f"job-{job['id']}-{job['name']}.log").write_text(log.replace(token, "[REDACTED]"))
    (out / "pipelines.json").write_text(json.dumps(pipelines, indent=2) + "\n")
    print(f"saved to {out}")


if __name__ == "__main__":
    main()
