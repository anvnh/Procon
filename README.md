# HEXUDON

## Phân chia trách nhiệm

- **C++ (`cpp/src/`)**: toàn bộ xử lý và tính toán — chuẩn hóa dữ liệu API chính thức, kiểm tra game, vai trò, nhiên liệu, mô phỏng, tối ưu, mã hóa lệnh, thống kê, seed, budget, deadline và thời gian retry. Báo cáo và trạng thái kiểm tra hợp lệ được tạo ở C++.
- **Python (`hexudon/`)**: đọc cấu hình/JSON, gọi API, kiểm tra schema HTTP, chuyển JSON tới C++, gửi nguyên kết quả về server, lưu checkpoint và in log. Python không tính lại điểm, thống kê, luật hay kế hoạch.
- **`native_bridge.py`** thay cho `cpp_solver.py`: chỉ chạy binary, gửi/nhận JSON và chuyển lỗi tiến trình; không có thuật toán giải hoặc xác nhận lại kết quả.
- **`runner.py`**: vòng giao tiếp API, quản lý GET/POST và chống gửi trùng. Các phép tính được gọi qua C++; file này vẫn cần cho `run-api`/`play-api`.
- **`api.py`, `config.py`, `wire.py`, `cli.py`**: HTTP, cấu hình, adapter JSON và giao diện lệnh. `__main__.py` là điểm chạy package; `__init__.py` xuất giao diện bridge.
- **`benchmarks/`, `tests/`**: dữ liệu thử và kiểm tra offline, không tham gia xử lý trong trận.

Thay đổi phép tính, luật hoặc chiến thuật trong C++; Python không có solver dự phòng. Sau khi sửa C++, build lại trước khi chạy Python.

## Một lệnh để build, test và chạy

Không cần `.venv` hay cài thư viện Python ngoài (chỉ dùng thư viện chuẩn Python 3).

Mặc định build C++, rồi dry-run server đúng một vòng; không POST:

```bash
./run.sh
```

Thêm `--test` để chạy toàn bộ unit test trước khi chạy:

```bash
./run.sh --test
```

Chạy liên tục và cho phép POST trong Practice:

```bash
./run.sh --submit
```

Active vẫn bắt buộc xác nhận rõ ràng:

```bash
./run.sh --submit --confirm-active
```

Script cũng chuyển tiếp các subcommand offline sau khi build:

```bash
./run.sh roles --input examples/normalized_before_roles.json --output /tmp/roles.json
./run.sh solve --input examples/normalized_day1.json --output /tmp/plan.json
./run.sh rollout --input examples/normalized_day1.json --output /tmp/rollout.json
```

Nếu không muốn dùng script, các bước tương đương là:

```bash
sh cpp/build.sh
python3 -m unittest discover -s tests -q
python3 -m hexudon run-api --once
```
