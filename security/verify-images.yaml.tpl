# S02 hardened state. Render with: python3 scenarios/run.py render-policy
# Target: Kyverno 1.20.0. Cosign v3 bundle support is NOT documented: test first.
apiVersion: policies.kyverno.io/v1
kind: ImageValidatingPolicy
metadata:
  name: verify-demo-images
spec:
  validationActions: [Deny]
  failurePolicy: Fail
  webhookConfiguration:
    timeoutSeconds: 15
  evaluation:
    background:
      enabled: false
  credentials:
    secrets: [gitlab-registry]   # must exist in the kyverno namespace
  matchConstraints:
    namespaceSelector:
      matchLabels:
        kubernetes.io/metadata.name: demo-app
    resourceRules:
      - apiGroups: [""]
        apiVersions: ["v1"]
        operations: ["CREATE", "UPDATE"]
        resources: ["pods"]
  matchImageReferences:
    - glob: "*"
  attestors:
    - name: lab
      cosign:
        key:
          data: |
__COSIGN_PUBLIC_KEY__
        ctlog:
          insecureIgnoreTlog: true   # lab signs without a transparency log
          insecureIgnoreSCT: true
  validations:
    - expression: >-
        images.containers.map(image, verifyImageSignatures(image, [attestors.lab])).all(e, e > 0)
      message: image signature verification failed
