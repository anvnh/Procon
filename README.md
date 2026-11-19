# HEXUDON

## Một lệnh để build, test và chạy

Mặc định build C++, chạy toàn bộ test rồi dry-run server đúng một vòng; không POST:

```bash
./run.sh
```

Chạy liên tục và cho phép POST trong Practice:

```bash
./run.sh --submit
```

Active vẫn bắt buộc xác nhận rõ ràng:

```bash
./run.sh --submit --confirm-active
```

Script cũng chuyển tiếp các subcommand offline sau khi build và test:

```bash
./run.sh solve --input examples/normalized_day1.json --output /tmp/plan.json
./run.sh rollout --input examples/normalized_day1.json --output /tmp/rollout.json
```

Nếu không muốn dùng script, các bước tương đương là:

```bash
sh cpp/build.sh
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m hexudon run-api --once
```
