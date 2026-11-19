# Chiến lược tối ưu PROCON 2026 – HEXUDON

*Tài liệu kỹ thuật phục vụ thi đấu, phiên bản thực nghiệm. Nguồn luật: `Procon 2026.pdf`; nguồn workflow API: `Techinical_Presentation.pptx`. Các nhận xét về hiệu quả thuật toán là suy luận và kết quả mô phỏng của dự án, **không phải cam kết về xếp hạng**.*

## I. Tư duy chiến lược: tối ưu đúng tiêu chí chấm

HEXUDON là bài toán **Multi-Agent Team Orienteering Problem** kết hợp **Resource-Constrained Shortest Path**, **Rendezvous Scheduling** và **Rolling-Horizon Planning**. Tác tử tuần tra thu thập udon và tiêu thụ nhiên liệu; tác tử tiếp tế có thể di chuyển không mất nhiên liệu. Mục tiêu không phải chỉ là tối đa số lượt ghé quán.

Ký hiệu:

- `U` = số loại udon khác nhau đã thu được trong toàn trận;
- `D_d` = số loại khác nhau được thu trong ngày thứ `d`;
- `S` = tổng số phần udon trong toàn trận;
- `T` = tổng thời gian phản hồi của các lần nộp hợp lệ.

Tiêu chí chính thức là tối ưu **theo thứ tự từ trái sang phải**:

`maximize (U, sum(D_d), S, -T)`.

Do đó, việc lấy thêm một loại mới có thể quan trọng hơn hàng chục lượt ghé lại loại cũ. Tương tự, sau khi đã phủ toàn bộ loại của trận, cần tối đa tổng độ đa dạng từng ngày; chỉ sau đó mới đẩy số phần. Việc cắt giảm thời gian CPU phải tuân theo deadline, nhưng tốc độ nộp chỉ là tie-break cuối cùng.

**Đánh giá thuật toán:** Trong lúc xây tour, thuật toán dùng một utility tạm `1,000,000*new_match + 15,000*new_day + 80*servings`, giảm theo thời gian thực hiện. Utility **không phải định nghĩa điểm chính thức**; mỗi phương án hoàn chỉnh đều được mô phỏng và so sánh lại bằng tuple lexicographic `(new_match_types, day_types, servings)`.

## II. Mô hình toán học và quy tắc chính xác

### 1. Mạng lưới lục giác

Bản đồ hình lục giác được lưu thành `cell_id = row*width + col`, với kiểu offset **even-r** (các hàng chẵn lệch phải). Một ô kết nối tối đa 6 ô; Pond không đi được. Quân có thể đi vào ô chứa quân khác.

Mỗi cạnh `u → v` dùng tài nguyên của **ô xuất phát `u`**:

| Địa hình u | Số step cho lần di chuyển | Fuel của xe tuần tra |
|---|---:|---:|
| Plain | 2 | 1 |
| Mountain | 3 | 2 |
| Road/Smooth | 1 | 2 |
| Road/Congested | 2 | 2 |
| Road/Traffic jam | 4 | 2 |
| Pond | Không đi | Không áp dụng |

Lưu ý: vì chi phí theo ô rời đi, bài toán shortest-path là **có hướng về chi phí** ngay cả khi lưới cho phép đi hai chiều. Tối ưu số ô hay tối ưu thời gian mà không quản lý fuel đều có thể thất bại.

### 2. Ràng buộc nhiên liệu và bước

Tại thời điểm `t`, với xe tuần tra `i` ở `u`, nhiên liệu `f_i`, hành động move tới `v` hợp lệ khi:

- `v` là một trong sáu ô kề `u`, không phải Pond;
- `f_i >= fuel_cost(u)`;
- `t + time_cost(u) <= steps_today`.

Sau lệnh: `f_i ← f_i - fuel_cost(u)` và `t ← t + time_cost(u)`.

Bất kỳ vi phạm nào cũng có thể khiến cả bản nộp không hợp lệ. Do đó **bộ lập kế hoạch không được dựa vào xử lý lỗi của server**; trước khi xuất cần tự mô phỏng và xác nhận tất cả hành động.

### 3. Refueling và đồng bộ hóa thời gian

Xe tiếp tế có nhiên liệu vô hạn và không mất fuel khi move, nhưng vẫn mất step theo địa hình. Khi xe tiếp tế và tuần tra ở cùng ô ít nhất một step, nhiên liệu xe tuần tra được khôi phục tối đa.

Để hạn chế rủi ro do diễn giải thời điểm đến ô, bản v1 **chèn lệnh wait ≥ 1 step** tại điểm hẹn sau khi cả hai xe đã đến. Điều này có thể kém tối ưu so với những lịch phức tạp được máy chủ chấp nhận nhưng dễ kiểm chứng và tránh va phải giới hạn nhiên liệu.

### 4. Tồn kho và thu thập

- Spot chỉ nằm trên Plain, mỗi spot gắn với đúng một franchise/loại udon.
- Mỗi xe tuần tra chỉ được lấy tối đa một phần/spot/ngày, dù ghé lại nhiều lần.
- Stock tại spot giảm khi thu thập, được phục hồi tối đa đầu ngày.
- Stock độc lập theo đội, không bị xe đội khác lấy mất.
- Mỗi xe có thể lấy nhiều spot khác nhau, và một franchise có thể có nhiều spot.
- Bot tính cả việc tự động thu udon khi **đi ngang qua spot** trên đường tới mục tiêu khác, không chỉ tại mục tiêu cuối.

**Giả định thận trọng của bộ mô phỏng:** đứng sẵn trên spot khi bắt đầu ngày mới không tự tạo một lượt "đến"; cần rời rồi quay lại mới bảo đảm thu được. Cần xác thực điều này với Practice vì đề chỉ định thu khi `arrives at a spot`.

### 5. Bối cảnh nhiều ngày

Trận kéo dài 4–10 ngày; số step mỗi ngày có thể khác nhau. Fuel và vị trí của xe được giữ từ ngày trước, tồn kho được làm đầy, và trạng thái Road được cập nhật theo lưu lượng từ 1–2 ngày trước của **toàn bộ đội**. Trạng thái Road ổn định trong cùng ngày và được cung cấp khi ngày bắt đầu.

Vì không quan sát được tương lai của đối thủ, việc cố tối ưu duy nhất một tuyến cho cả 10 ngày có độ rủi ro cao. Hướng được chọn là **rolling horizon**: vào đầu ngày lấy state mới từ server, tối ưu lại từ điểm xuất phát/fuel/road/stock thực tế, rồi kiểm tra và nộp.

## III. Chiến lược giải đã lập trình

### Bước 1 – Chuẩn hóa, kiểm tra dữ liệu

Các trường tối thiểu: kích thước lưới, địa hình từng ô, danh sách spot và franchise/stock, danh sách tác tử (ID, position, role, fuel), số step hôm nay, số ngày, tình trạng Road từng ô (từ ngày 2) và lịch sử những loại đã nhận của cả trận.

Bất kỳ dữ liệu quan trọng nào thiếu đều dẫn tới lỗi rõ ràng, không được phép tự suy diễn. Tách hai lớp: **server contract** → **normalized game**. Core solver và simulator hoàn toàn độc lập API.

### Bước 2 – Chọn loại xe trước trận

Mỗi xe được chọn cố định Patrol hoặc Refueling. Vì thông tin cấu hình có thể ảnh hưởng mạnh đến lựa chọn, chương trình có `select_roles()`:

1. Ước lượng độ gần trung tâm các spot của từng vị trí xuất phát bằng khoảng cách lục giác;
2. Tạo một số cấu hình một xe tiếp tế, hoặc hai xe nếu số agent đủ nhiều và fuel có khả năng giới hạn;
3. Chạy **rollout 1–2 ngày** với giả định giao thông dự báo giữ nguyên/giữ smooth; chấm mỗi cấu hình theo `U, sum(D_d), S`;
4. Chọn cấu hình tốt nhất theo điểm mô phỏng. Khi chốt, role không thay đổi.

Cấu hình không có xe tiếp tế chỉ được xét khi nhiên liệu rất dư so với cả thời lượng trận. Điều này hạn chế trường hợp nhiều xe rất nhanh hết nhiên liệu và phải đứng yên nhiều ngày.

**Chưa tối ưu hoàn toàn:** lựa chọn role theo mô phỏng 2 ngày vẫn mang tính heuristic và có thể yếu ở những trận dài hoặc địa hình phức tạp.

### Bước 3 – Tiền xử lý đồ thị theo thời gian/nhiên liệu

Dùng hai bộ giải:

1. **Dijkstra thời gian cho Refueling Car:** tìm đường nhanh nhất không cần xét fuel.
2. **Resource-Constrained Dijkstra cho Patrol Car:** trạng thái `(cell, remaining_fuel)`, nhãn chi phí là thời gian. Giữ nhiều nhãn Pareto cho cùng một ô: đường đến nhanh hơn nhưng tiêu tốn nhiên liệu hơn, hoặc đường chậm hơn nhưng còn nhiều fuel hơn.

Ví dụ minh họa: Một đoạn Road Smooth mất 1 step nhưng 2 fuel; một đoạn Plain mất 2 step nhưng chỉ 1 fuel. Tùy fuel hiện tại, đường vòng qua Plain có thể giúp đi tiếp hoặc quay lại điểm tiếp tế trong khi đường nhanh nhất khiến xe bị mắc kẹt.

### Bước 4 – Chọn trạm tiếp tế (hub)

Điểm tiếp tế lý tưởng phụ thuộc vào:

- Mức độ gần các spot có franchise chưa thu được;
- Khả năng chạy tới hub của xe tiếp tế trong ngày;
- Vị trí các Patrol thiếu nhiên liệu;
- Khả năng tiếp cận nhiều tuyến spot khác nhau;
- Khoảng cách với các hub khác, nếu có 2 xe tiếp tế.

Bot tạo các hub tiềm năng quanh spot và vị trí hiện tại của xe tiếp tế. Một số layout được thử, kể cả giữ xe ở vị trí cũ. Refueling Car di chuyển sớm tới hub và đứng chờ đến hết ngày. Xe tuần tra được phép quay về hub, đợi đúng một bước, sau đó xuất phát với bình đầy.

**Ưu điểm:** lịch tiếp tế rất dễ kiểm chứng, một hub có thể phục vụ nhiều Patrol không cần sở hữu riêng một xe tiếp tế. **Nhược điểm:** khi các nhóm spot nằm xa nhau, tanker di động với nhiều điểm hẹn có thể tốt hơn.

### Bước 5 – Lập kế hoạch đa tác tử

Thay vì xây tour hoàn chỉnh tuần tự cho xe 1 rồi xe 2 (dễ trùng nhiệm vụ), bot lập kế hoạch **đan xen**:

1. Mỗi vòng tạo các ứng viên `patrol -> spot`, bao gồm đường trực tiếp và đường vòng về hub nạp nhiên liệu rồi đi tiếp;
2. Đường nào cũng phải thỏa hạn nhiên liệu và step, kể cả thời gian đợi;
3. Tính **marginal contribution** của tất cả spot xe có thể đi qua trên đường đi, có xét stock và số lần ghé đã dùng;
4. Ước lượng số loại mới của trận, loại mới của ngày, số phần và thời gian lộ trình;
5. Chọn ứng viên có giá trị lớn, cập nhật stock, loại đã nhận và trạng thái tác tử; lặp tới hết khả năng bổ sung;
6. Thêm wait cho phần step chưa sử dụng.

Randomized tie-break tránh việc luôn mắc cùng một lựa chọn greedily. Phần tìm đường giữ các lựa chọn Pareto chứ không chỉ giữ đường nhanh nhất. Nhờ vậy các xe có thể chia nhau các franchise và trở lại tiếp tế ở các thời điểm khác nhau.

### Bước 6 – Multi-start / lựa chọn kết quả

Bot thử nhiều bố trí hub khác nhau và các seed khác nhau (tham số `--trials`, `--seconds`). Mỗi kết quả được chạy qua **bộ mô phỏng độc lập** rồi so sánh tuple `(U_mới, D_ngày, S_ngày)`; nếu bằng nhau ưu tiên trạng thái fuel cuối ngày tốt hơn.

Có phương án fallback toàn wait đảm bảo không phát sinh di chuyển vượt hạn nếu dữ liệu hợp lệ. Việc này rất quan trọng cho sự ổn định trên server, nhưng fallback có thể ghi điểm thấp.

### Bước 7 – Nộp qua API

Luồng API đã có trong `hexudon/runner.py`, dùng cấu hình `.env` và adapter contract ở `hexudon/wire.py`. Ngày API bắt đầu từ 0; C++ mã hóa move thành hướng 0–5 và wait thành số âm, Python chỉ bọc ma trận đó vào payload HTTP. `run-api` lấy lịch sử loại đã thu từ server, kiểm tra deadline/ngày trước khi POST và lưu checkpoint để tránh gửi lại request có kết quả chưa xác định. Nếu server ẩn bản đồ khi chọn xe, bot dùng `HEXUDON_AGENT_TYPES`, hoặc chọn xe cuối làm tiếp tế nếu chưa cấu hình.

Quy trình theo PowerPoint:

**Active:** `GET config` → `POST agent-types` → `GET day` → `POST actions`.

**Practice:** `GET config` với ID `game_id:team_id` → `POST agent-types` → `GET day` → `POST practice/actions`.

Các lần gửi action phải tránh tần suất quá dày; đề cho phép nộp lại trong giới hạn nhưng bản hợp lệ cuối cùng được chọn, đồng thời cảnh báo hành vi gây gián đoạn bằng quá nhiều yêu cầu.

Trước khi POST, kiểm tra JSON bằng OpenAPI chính thức, sau đó dùng endpoint Practice để xác minh trạng thái thực của ngày sau. **Không coi thành công HTTP là bằng chứng kế hoạch hợp lệ theo luật.**

## IV. Cách xây dựng bản cạnh tranh mạnh hơn

Hiện tại chương trình là nền tảng **đã chạy và mô phỏng được**, không phải nghiệm tối ưu lý thuyết. Lộ trình nâng cấp theo lợi ích/rủi ro:

| Ưu tiên | Nâng cấp | Tác dụng | Độ phức tạp |
|---:|---|---|---|
| 1 | Đối chiếu simulator với server Practice bằng token đội | Xác nhận timing và trạng thái thật sau nộp | Thấp–trung bình |
| 2 | Large Neighborhood Search (LNS) trên route đã có | Thay cụm/đổi thứ tự spot giữa xe, cải thiện score | Trung bình |
| 3 | Multi-stop dynamic tanker rendezvous | Giải cứu xe xa hub, giảm đường quay về | Cao |
| 4 | Beam search/Monte-Carlo 2–3 ngày | Đánh đổi lợi ích hiện tại và vị trí/nhiên liệu ngày sau | Cao |
| 5 | CP-SAT/MILP cho instances nhỏ | Tạo cận trên/benchmark và nghiệm tốt với thời gian đủ | Cao |
| 6 | Online tuning từ Practice (Bayesian/Hyperband) | Tối ưu số tanker, số hub, utility/timing | Trung bình |
| 7 | RL học từ nhiều trận tự mô phỏng | Có thể học điều phối động, cần nhiều data và kiểm chứng | Rất cao |

**Tại sao không RL ngay?** Chưa có đủ trạng thái và mô phỏng xác minh tuyệt đối theo server, nên chính sách RL dễ học theo sai luật và tạo nước đi invalid. Trước tiên cần một baseline giải bằng thuật toán đủ chắc, có kiểm thử và dữ liệu Practice. Sau đó mới có thể dùng RL để cải thiện việc chọn điểm hẹn/phân vai, nhưng vẫn phải để bộ validator chặn hành động bất hợp lệ.

## V. Thử nghiệm và kết quả đã có

### A. Bộ kiểm thử luật – 16/16 đạt

Các test kiểm tra: tính đối xứng liên kết even-r; chi phí move theo ô xuất phát; 3 trạng thái road; không vào Pond; không đi ô không kề; chặn move khi thiếu thời gian/fuel; tiếp nhiên liệu qua 1 step đứng chung; stock dùng chung theo đội; mỗi Patrol thu tối đa 1 lần/spot/ngày; Refueling không thu; lexicographic score; role selection; định dạng adapter; các bản đồ sinh ngẫu nhiên.

16 test core tiếp tục được giữ. Bộ test API bổ sung kiểm tra `.env`, enum, mã hướng, wait, ngày bắt đầu từ 0, luồng nhiều ngày, deadline, reset và request có kết quả chưa xác định. Chạy toàn bộ bằng `python -m unittest discover -s tests -v`; test API dùng HTTP transport giả lập, chưa thay thế đối chiếu server thật.

### B. Benchmark bản đồ tổng hợp – 30 mẫu (seed 0–29)

Mỗi map 8×8, 18 spot với 9 loại franchise, 4 agents (3 Patrol + 1 Refueling), sức chứa fuel 10, 36 step. So sánh:

- Baseline: Patrol chọn điểm đạt loại mới rồi gần nhất, **không lên lịch tiếp tế**.
- Bot: Multi-agent fuel-aware, layout hub + multi-start, mô phỏng xác thực.

| Chỉ tiêu | Baseline | Bot mới |
|---|---:|---:|
| Số loại khác nhau trong trận/ngày (trung bình) | 9,00 | 9,00 |
| Số phần udon trong ngày (trung bình) | 15,83 | 22,90 |
| Số bản đồ có tuple score tốt hơn | – | 30/30 |

**Giới hạn của benchmark:** Đây chỉ là mẫu bản đồ tự sinh, không đại diện chắc chắn cho phân phối bản đồ chính thức. Trong bộ này cả hai đều đạt 9/9 loại, nên phần cải thiện xuất hiện ở số phần, không phải mục tiêu số loại. Cần lặp benchmark với bản đồ quy mô lớn, độ nhiên liệu thấp, vị trí spot thưa và nhiều ngày.

Kết quả lịch sử của phiên bản Python nằm trong `benchmarks/results.json`; không còn tái lập bằng backend Python đã bỏ. Script `python benchmarks/compare.py --maps 30` hiện đo solver C++ và ghi dữ liệu mới vào `/tmp/hexudon-benchmark.json`.

### C. Ví dụ 1 ngày trong dự án

Dữ liệu `examples/normalized_day1.json` là instance 8×8, 4 xe, 8 loại udon. Với lệnh:

```bash
python -m hexudon solve --input examples/normalized_day1.json --trials 7 --seconds 3
```

Bộ mô phỏng đã báo **8 loại, 16 phần**, không có lệnh di chuyển bất hợp lệ. Đây là kiểm thử offline có thể tái lập trong thư mục code.

## VI. Những điểm phải làm để thi đấu chính thức

1. Request schema, enum và mã hướng đã đối chiếu OpenAPI/tài liệu Formats; cần xác nhận response và semantics tiếp tế/thu udon trên server Practice bằng token đội.
2. Chạy unit tests, fuzz tests, và so sánh chính xác state server với state simulator trên nhiều ngày.
3. Bảo toàn lịch sử các loại udon thu được trong những ngày trước; không suy đoán từ lộ trình chưa được server chấp nhận.
4. Thử nhiều tổ hợp fuel capacity, diện tích, số xe, số ngày, traffic; đo `(U, sum(D_d), S, thời gian solver)`.
5. Phát triển LNS + dynamic refueling nếu muốn tranh điểm cao ở bản đồ khó.
6. Nộp ở đúng thời điểm, đúng endpoint, đúng token của đội; không spam request hoặc động vào trận Active ngoài ý muốn.

**Tóm lại:** Kiến trúc được đề xuất là hệ thống định tuyến tối ưu gần đúng có ràng buộc, được kiểm tra bằng simulator, rồi liên tục lập kế hoạch lại trên trạng thái server mỗi ngày. Đây là hướng thực dụng và có thể nâng cấp theo số liệu Practice; chưa có căn cứ để khẳng định là thuật toán tối ưu nhất trong mọi trận HEXUDON.
