#!/usr/bin/env python3
"""Render A1B0 controller manifests from source files (no third-party deps).

Produces manifests/03-controller.yaml containing:
  - ConfigMap with runtime.py + autoscaler.py + telemetry.py (controller code)
  - ConfigMap with the collector script (locustfile.py + telemetry_writer.py)
  - Deployment + Service for the controller
  - NetworkPolicy restricting snapshot POST to collector pods

The controller reuses the digest-pinned Locust image already present in the
cluster, so no image build or registry credential is required.

Token/handshake secret is intentionally NOT rendered here: it is created at
deploy time with `kubectl create secret generic` and never written to the repo.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFESTS = ROOT / "manifests"
COLLECTOR_IMAGE = ("docker.io/locustio/locust@sha256:"
                   "9418a4e4731623b2d62eb17ea9c1c6dbbfa1a3258d392694a88f8e2f8c93d507")
NAMESPACE = "phd-ms-autoscale-a1b0"


def indent_block(text, spaces):
    pad = " " * spaces
    return "".join(pad + line + "\n" for line in text.splitlines())


def configmap(name, files, labels_extra=""):
    parts = [f"apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: {name}\n"
             f"  namespace: {NAMESPACE}\n  labels:\n"
             f"    research.umbuton.ac.id/project: phd-microservice-autoscaling\n"
             f"    research.umbuton.ac.id/arm: a1b0\n{labels_extra}data:\n"]
    for filename, text in files.items():
        parts.append(f"  {filename}: |\n")
        parts.append(indent_block(text, 4))
    return "".join(parts)


def controller_sources():
    """Return controller modules packaged in the controller ConfigMap."""
    return {
        "runtime.py": (ROOT / "controller" / "runtime.py").read_text(),
        "autoscaler.py": (ROOT / "controller" / "autoscaler.py").read_text(),
        "telemetry.py": (ROOT / "controller" / "telemetry.py").read_text(),
    }


def render():
    locust_src = (ROOT / "collector" / "locustfile.py").read_text()
    writer_src = (ROOT / "collector" / "telemetry_writer.py").read_text()

    controller_cm = configmap("a1b0-controller-script", controller_sources())
    collector_cm = configmap("a1b0-collector-script",
                             {"locustfile.py": locust_src,
                              "telemetry_writer.py": writer_src})

    controller_deploy = f"""apiVersion: apps/v1
kind: Deployment
metadata:
  name: a1b0-controller
  namespace: {NAMESPACE}
  labels:
    app: a1b0-controller
    research.umbuton.ac.id/project: phd-microservice-autoscaling
    research.umbuton.ac.id/arm: a1b0
spec:
  replicas: 1
  selector:
    matchLabels:
      app: a1b0-controller
  template:
    metadata:
      labels:
        app: a1b0-controller
        research.umbuton.ac.id/arm: a1b0
    spec:
      schedulerName: default-scheduler
      serviceAccountName: a1b0-controller-sa
      automountServiceAccountToken: true
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        runAsGroup: 1000
        fsGroup: 1000
      containers:
      - name: controller
        image: {COLLECTOR_IMAGE}
        imagePullPolicy: IfNotPresent
        command: ["python", "/opt/a1b0/runtime.py"]
        securityContext:
          allowPrivilegeEscalation: false
          privileged: false
          readOnlyRootFilesystem: true
          capabilities:
            drop: ["ALL"]
        env:
        - name: RUN_ID
          value: "a1b0-admission"           # patched by the runner per run
        - name: ACTUATED
          value: "false"                    # shadow until admission PASS
        - name: POD_NAMESPACE
          value: "{NAMESPACE}"
        - name: TARGET_DEPLOYMENT
          value: "frontend"
        - name: TARGET_RPS_PER_POD
          value: "20"
        - name: P90_GUARDRAIL_MS
          value: "500"
        - name: FRESHNESS_SECONDS
          value: "5"
        - name: LOOP_SECONDS
          value: "5"
        - name: DECISION_LOG
          value: "/var/log/a1b0/decisions.jsonl"
        - name: A1B0_STATE_TOKEN
          valueFrom:
            secretKeyRef:
              name: a1b0-controller-token
              key: token
        ports:
        - name: snapshot
          containerPort: 8099
        readinessProbe:
          httpGet:
            path: /healthz
            port: 8099
          initialDelaySeconds: 3
          periodSeconds: 5
        livenessProbe:
          httpGet:
            path: /healthz
            port: 8099
          initialDelaySeconds: 10
          periodSeconds: 10
        resources:
          requests: {{cpu: "100m", memory: "96Mi"}}
          limits: {{cpu: "500m", memory: "256Mi"}}
        volumeMounts:
        - name: script
          mountPath: /opt/a1b0
          readOnly: true
        - name: decisions
          mountPath: /var/log/a1b0
      volumes:
      - name: script
        configMap:
          name: a1b0-controller-script
      - name: decisions
        emptyDir: {{}}
---
apiVersion: v1
kind: Service
metadata:
  name: a1b0-controller
  namespace: {NAMESPACE}
  labels:
    app: a1b0-controller
    research.umbuton.ac.id/arm: a1b0
spec:
  type: ClusterIP
  selector:
    app: a1b0-controller
  ports:
  - name: snapshot
    port: 8099
    targetPort: 8099
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: a1b0-controller-ingress
  namespace: {NAMESPACE}
  labels:
    research.umbuton.ac.id/arm: a1b0
spec:
  podSelector:
    matchLabels:
      app: a1b0-controller
  policyTypes: ["Ingress"]
  ingress:
  - from:
    - podSelector:
        matchLabels:
          research.umbuton.ac.id/role: collector
    ports:
    - protocol: TCP
      port: 8099
"""

    out = MANIFESTS / "03-controller.yaml"
    out.write_text(controller_cm + "---\n" + collector_cm + "---\n" + controller_deploy)
    print(f"rendered {out} ({len(out.read_text())} bytes)")


if __name__ == "__main__":
    render()
