# Runbook kịch bản lõi (hạn 3 ngày, từ 14/12/2026)

## Kết quả ngày 14/12/2026 (N=3 mỗi chế độ)

| Kịch bản | Baseline | Hardened |
| --- | --- | --- |
| S05 | api và decoy đều trả 200 (b1–b3) | api 200, decoy timeout (h1–h3) |
| S06 | lệnh shell chạy, chưa có sensor | 1 alert đúng pod mỗi lần, trễ 0,215–0,229 s, probe hợp lệ 0 alert (h1–h3) |

Điều kiện: image digest `sha256:7bdaa25d…c041` (pipeline 59, **chưa ký**), cùng
pod cho hai chế độ. Falco chart 9.2.2 (Falco 0.45.2) chỉ chạy trên `k8s-worker`,
nên không quan sát được controller. Evidence nằm ở `evidence/` (không commit).
NetworkPolicy và Falco hiện vẫn đang bật trên lab.

| Kịch bản | Baseline | Hardened |
| --- | --- | --- |
| S01 (N=1) | pipeline 72 pass dù có secret giả | pipeline 71 fail, `secret findings: 1` |
| S02 (N=3) | image chưa ký được nhận và chạy (b1–b3) | chưa ký bị từ chối `no signatures found`, đã ký chạy (h1–h3) |

S02 hardened dùng Kyverno 1.20.0, xác minh được chữ ký Cosign v3 của pipeline 70
(digest `sha256:c7ff0300…3686`). Thử khóa khác: bị từ chối
(`evidence/S02/wrong-key`, dry-run). Pipeline 67 còn cho thấy gate quét image
chặn 10 lỗ hổng HIGH. Argo CD chưa triển khai, đường GitOps chưa kiểm chứng.

Mọi lệnh `kubectl` phải dùng context của lab
(`https://10.20.0.15:6443`), không dùng context EKS mặc định. Đặt `CTX=<tên>`.

## Thứ tự

1. Lab thông; pipeline `main` qua job `sign-image-and-sbom`. Ghi digest đã ký.
   Digest cũ chưa ký (pipeline 57/59) dùng làm input unsigned.
2. Node pull được image từ `gitlab.lab.home.arpa:5050`. Tạo namespace
   (`security/namespaces.yaml`) và secret `gitlab-registry` (deploy token chỉ
   `read_registry`) trong `demo-app`, `demo-decoy`.
3. `python3 scenarios/run.py render-workloads --image <signed> | kubectl --context $CTX apply -f -`
4. Chạy **baseline của cả S05, S06, S02** trước khi cài control nào:
   `python3 scenarios/run.py run S05 --mode baseline --run-id b1 --context $CTX`
   (S02 thêm `--unsigned <ref> --signed <ref>`).
5. S05: `kubectl --context $CTX apply -f security/network-policy.yaml`, chạy `--mode hardened`.
6. S06: cài Falco chart 9.2.2 với `security/falco-values.yaml` vào namespace
   `falco`, chạy `--mode hardened` ba lần.
7. S02: cài Kyverno chart 3.10.0 (xem rủi ro bên dưới), rồi
   `python3 scenarios/run.py render-policy --public-key cosign.pub | kubectl --context $CTX apply -f -`,
   chạy `--mode hardened`.
8. Argo CD (đường hợp lệ) làm sau khi ba kịch bản trên có evidence.

## S01 (làm qua GitLab, không qua script)

Trên một branch demo, thêm chuỗi giả `LAB_FAKE_SECRET_` + 16 ký tự.
Baseline: branch có job `secret-scan` bị tắt, pipeline đi tiếp. Hardened: cùng
file, job bật, pipeline fail. Lưu URL pipeline, commit SHA, `secret-summary.json`.
Branch feature không publish image, nên chỉ kết luận "pipeline bị dừng".

## Rủi ro phải thử trước

- Tài liệu Kyverno 1.20 không nói có xác minh được bundle format của Cosign v3.
  Thử ngay với digest đã ký. Nếu fail, ký lại bằng format cũ
  (`--new-bundle-format=false`, cần chỉnh `ci/sign-image.sh`) và ghi deviation.
- Kyverno pod cần phân giải `gitlab.lab.home.arpa` (thêm `hosts` vào CoreDNS)
  và tin CA của lab. Kiểm khóa CA bằng `helm show values kyverno/kyverno`.
- `gitlab-registry` cũng phải có trong namespace `kyverno`.
