# AutoTik-Lite

Docker mặc định chạy [tik.py](tik.py) với hai dịch vụ Northflank. Bản Windows vẫn dùng Playwright. Xem [cấu hình và cách quay lui](NORTHFLANK-TIK.md) trước khi triển khai. Tài liệu về giao diện trình duyệt, Discord và Telegram phía dưới áp dụng cho `python main.py`.

[Northflank](#northflank) · [Proxy IP nhà (Tailscale)](#proxy-ip-nhà-qua-tailscale) · [Liveness Check](#liveness-check-trên-northflank) · [Discord](#discord-và-telegram-dự-phòng) · [Telegram](#theo-dõi-qua-telegram) · [Cảnh báo](#cảnh-báo-tác-vụ-chậm) · [Tài nguyên và thống kê ngày](#tài-nguyên-và-thống-kê-ngày) · [Cấu hình](#cấu-hình) · [AdBlock](#adblock) · [Đọc log](#đọc-log) · [Chờ Cloudflare](#chờ-cloudflare) · [Chẩn đoán popup](#chẩn-đoán-popup) · [Kiểm thử](#kiểm-thử) · [Docker Compose](#docker-compose) · [Windows](#windows)

---

## Northflank

Phương án vận hành chính sử dụng hai dịch vụ nền `autotik-lite` và `autotik-lite-2`. Sau khi các dịch vụ khởi động thành công, bạn có thể tắt máy cá nhân mà không cần chạy thêm Azure hay Windows.

### Chạy tik.py

Đặt `AUTOTIK_SITE=tikfollowers.com` cho `autotik-lite` và `AUTOTIK_SITE=tikfames.com` cho `autotik-lite-2`. Dùng lệnh mặc định của image. Xóa lệnh ghi đè `python main.py` nếu đã đặt. Mỗi dịch vụ dùng một replica và một volume riêng ở `/app/data`.

### Chế độ trình duyệt dự phòng (python main.py)

[Dockerfile](Dockerfile) đặt `AUTOTIK_BROWSER_ENGINE=seleniumbase` cho cả `autotik-lite` và `autotik-lite-2`. [sb_runtime.py](sb_runtime.py) chạy SeleniumBase Driver ở chế độ WebDriver tiêu chuẩn với Chromium và ChromeDriver cùng phiên bản từ Debian. Image dùng [requirements-server.txt](requirements-server.txt), không cài Playwright. Không ghi đè biến engine trên Northflank. Giữ `browser` bằng `chromium` trong config.

- Mỗi bộ điều phối tạo một trình duyệt khi cần, tái sử dụng tab rồi đóng khi rảnh. Lệnh WebDriver chạy tuần tự trên một luồng riêng để tránh đổi nhầm tab và giữ vòng lặp heartbeat hoạt động. Trạng thái chung vẫn nằm trong `/app/data`.
- Giữ bước chờ xác minh thủ công. Tác vụ không thao tác vào ô xác minh. Địa chỉ trang được kiểm tra lại trước khi đọc hoặc ghép script.
- Docker không hỗ trợ proxy yêu cầu tên đăng nhập và mật khẩu riêng. Nếu phát hiện hai biến này, trình duyệt sẽ từ chối khởi động. Không có cơ chế thử lại bằng kết nối trực tiếp. Bộ lọc tên miền và chặn popup dùng chức năng của Chromium, khác cơ chế theo dõi tab popup của Playwright.
- Môi trường Windows sử dụng bộ cài và đường chạy Playwright cũ. Các bài thử Playwright cục bộ không thay cho kiểm thử image.

**Triển khai**. Kiểm tra dung lượng và sao lưu volume của từng dịch vụ trước khi thay phiên bản Chromium. Build lại từ Dockerfile, kiểm tra SHA và log từng dịch vụ. Dòng `Browser engine: SeleniumBase / Chromium` xác nhận lựa chọn backend. Xác nhận thêm dòng Website, trạng thái mở trang, heartbeat, bộ nhớ và số lần khởi động lại. Nếu gặp lỗi, khôi phục image trước đó và volume tương ứng. Chỉ đổi biến môi trường sẽ không cài Playwright vào image mới.

**Thử image khi không có mạng ngoài**. Chạy các lệnh sau ở thư mục gốc bằng shell hỗ trợ chuyển hướng stdin. Dữ liệu thử nằm trong thư mục tạm.

```sh
docker build -t autotikl:sb .
docker run --rm --network=none -e AUTOTIK_SITE=tikfollowers.com autotikl:sb python main.py --test
docker run --rm --network=none -e AUTOTIK_SITE=tikfames.com autotikl:sb python main.py --test
docker run --rm --network=none -i autotikl:sb python - <qa/sb_runtime_check.py
```

### Likes và Followers trên Northflank

Từ bản đồng bộ với userscript PC v2.2.0, hai tác vụ này dùng [desktop.js](./scripts/desktop.js). Mỗi dịch vụ có thể đặt biến môi trường runtime `AUTOTIK_WEB_MODE` rồi triển khai lại.

| Giá trị | Hiệu ứng website |
| --- | --- |
| `normal` | Không thêm CSS giảm hiệu ứng. Mặc định khi chạy với `--show`. |
| `light` | Rút ngắn chuyển cảnh và giảm bóng, làm mờ. |
| `ultra` | Mặc định khi chạy nền. Giảm thêm trang trí và đọc trực tiếp đồng hồ khi có một bộ đếm hợp lệ. |

Sau khi build và triển khai, kiểm tra dòng `Likes / Followers · AUTOTIK_WEB_MODE = ultra` trong log nếu dùng mặc định chạy nền. Đặt `normal` để bỏ CSS tối ưu. Các cờ tiết kiệm tài nguyên của Chromium khi chạy nền vẫn giữ nguyên.

Script chỉ chọn **Not now** khi nhận diện được lời mời bật thông báo. Cơ chế chờ xác minh, lịch trả trang cho tác vụ khác, lưu dữ liệu và Views vẫn theo AutoTik-Lite. Dịch vụ không đọc dữ liệu Violentmonkey trên máy cá nhân.

### Thiết lập dịch vụ

- Dùng [Dockerfile](./Dockerfile) ở thư mục gốc. Bản dựng tự cài Chromium và chạy kiểm thử mô phỏng. Lệnh khởi động mặc định là `python tik.py`. Ứng dụng không mở cổng HTTP.
- Với gói **0.2 vCPU / 512 MB RAM**, bắt đầu với `1` instance cho mỗi dịch vụ và `max_pages = 1`. Theo dõi mức RAM thực tế khi Chromium mở trang.
- Để giữ lịch cục bộ, thống kê, thời hạn chờ HTTP 429 và ID tin nhắn Telegram qua các lần triển khai, gắn vùng lưu trữ riêng cho từng dịch vụ tại `/app/data` (cho phép UID `10001` ghi dữ liệu). Volume của Docker Compose không tự áp dụng trên Northflank.
- Sau khi thay đổi biến môi trường, triển khai lại dịch vụ tương ứng và kiểm tra dòng `Website` trong log. Nếu sửa cấu hình đóng gói trong image, cần build lại.

### Chia tác vụ theo tên miền

Bảng dưới đây minh họa cách chia đều 6 tác vụ (khi bật đủ 3 mục trong `services`). Tên dịch vụ không tự quyết định website — cần khai báo rõ qua `AUTOTIK_SITE`.

| Dịch vụ | `AUTOTIK_SITE` | `SERVICE_NAME` (tùy chọn) | Log khởi động dự kiến |
| --- | --- | --- | --- |
| `autotik-lite` | `tikfollowers.com` | `autotik-lite` | `Website: tikfollowers.com · 3 tác vụ` |
| `autotik-lite-2` | `tikfames.com` | `autotik-lite-2` | `Website: tikfames.com · 3 tác vụ` |

> **Lưu ý:** `tik.py` yêu cầu khai báo một website. Riêng với `main.py`, nếu **không đặt** hoặc **để trống** `AUTOTIK_SITE`, tiến trình dùng toàn bộ danh sách `sites` trong [config.json](./config.json) (mỗi dịch vụ chạy cả 6 tác vụ). Chia theo tên miền giúp tránh chạy trùng, nhưng khi một dịch vụ dừng thì dịch vụ còn lại sẽ không tự chạy thay.

### Kiểm tra nhanh sau mỗi lần triển khai

1. Trong **Deployments** của từng dịch vụ, đối chiếu commit với nhánh `main` và xác nhận trạng thái `Running 1/1`.
2. Trong **Logs**, chọn bản triển khai mới nhất và kiểm tra dòng `Website` để chắc chắn tiến trình nhận đúng tên miền và số tác vụ.
3. Đối chiếu hai dòng `Website` và loại lịch giữa hai dịch vụ. Nếu cả hai cùng nhận một website và đều dùng `Lịch cục bộ`, tác vụ có thể chạy trùng.
4. Trong **Metrics** và **Events**, theo dõi RAM, CPU và số lần khởi động lại. Nếu xuất hiện `OOMKilled`, kiểm tra mức RAM ngay trước thời điểm đó.

---

## Proxy IP nhà qua Tailscale

Tính năng này **mặc định tắt** để giữ nguyên hành vi và mức RAM của các bản triển khai hiện tại. Khi bật, **chỉ lưu lượng trình duyệt** đi qua kết nối mã hóa Tailscale về IP nhà trên PC Windows (không mở cổng router, không cần IP tĩnh, tương thích CGNAT). **Redis, Discord, Telegram và Heartbeat vẫn kết nối trực tiếp từ Northflank** nên cảnh báo vẫn hoạt động cả khi PC tắt hoặc mất mạng.

> **Lưu ý quan trọng:**
> - **Giữ nguyên cơ chế xác minh bảo mật Cloudflare** — kết quả thực tế trên `autotik-lite` (đã xác nhận `Proxy: OK · Khác IP trực tiếp: CÓ`) vẫn gặp `Please complete the security check` trên Chromium headless Linux. Khi website đòi xác minh thủ công liên tục trên headless, hãy chạy userscript PC v2.2.0 trên Edge thật hoặc `python main.py --show` trên máy có màn hình.
> - **Gói 512 MB RAM:** chạy thêm `tailscaled` userspace trong mỗi container tốn khoảng **30–60+ MB RSS** (có thể cao hơn khi tải nặng). Hãy bật thử trên **1 service (`autotik-lite`) trước**, theo dõi RAM/OOMKilled trước khi bật cho `autotik-lite-2`.
> - **Không dùng `--ephemeral` và phải bật `Reusable`** cho Auth Key 24/7: gói Tailscale Personal miễn phí giới hạn 1.000 phút/tháng cho ephemeral resources, trong khi tagged resources cố định dùng hạn mức 50 thiết bị. Nếu `/app/data` đang là ổ tạm (`overlay`), cần key `Reusable` và nên gắn volume bền vững tại `/app/data` để giữ `/app/data/tailscale`, cookie và thống kê.
> - Nếu `tailscale` chưa đăng nhập (`Logged out`) hoặc chưa gắn exit node, `entrypoint.sh` sẽ tự tắt `tailscaled` để cổng `1056` đóng cứng (**fail-closed** thật, không rò IP Northflank), vẫn giữ Heartbeat/Discord/Telegram chạy.

### Cách 1: Tailscale Exit Node trên PC + userspace trong container (không cần cài phần mềm proxy phụ)

**Trên PC Windows:**
1. Cài Tailscale từ trang chính thức, đăng nhập tài khoản cá nhân (gói Personal miễn phí).
2. Mở PowerShell quyền Administrator và bật chế độ Exit Node (không bật Subnet Router để không lộ mạng LAN nhà):
   ```powershell
   tailscale set --advertise-exit-node
   ```
3. Mở **Tailscale Admin Console → Machines**, tìm PC Windows → **Edit route settings → Use as exit node**.
4. Chỉnh nguồn điện Windows để PC không tự ngủ khi bạn muốn duy trì kết nối (Settings → System → Power & battery → Screen and sleep).
5. Trong **Access controls (ACL)**, tạo tag riêng (ví dụ `tag:autotik-nf`) và chỉ cho phép tag đó đi ra Internet qua Exit Node (không mở `192.168.x.x` hoặc các thiết bị khác trong tailnet):
   ```json
   {
     "tagOwners": { "tag:autotik-nf": ["autogroup:admin"] },
     "acls": [
       { "action": "accept", "src": ["tag:autotik-nf"], "dst": ["autogroup:internet:*"] }
     ]
   }
   ```
6. Vào **Settings → Keys → Generate auth key**: bật **Reusable** (nếu dùng cho cả 2 service), **gắn `tag:autotik-nf`**, **tắt Ephemeral**. Lưu key ở nơi an toàn, **không đưa lên GitHub**.

**Trên Northflank (làm từng service, thử `autotik-lite` trước):**
1. Đảm bảo đã gắn volume riêng tại `/app/data` (UID `10001` ghi được) và bản build dùng image có `entrypoint.sh` + binary `tailscale`/`tailscaled`.
2. Trong **Environment** (biến lúc chạy / Secrets), thêm:

| Biến | Loại | Giá trị |
| --- | --- | --- |
| `AUTOTIK_TS_ENABLED` | Env | `1` |
| `AUTOTIK_TS_EXIT_NODE` | Secret | Tên máy hoặc Tailscale IP `100.x.y.z` của PC Windows |
| `AUTOTIK_TS_AUTHKEY` | Secret | Auth key vừa tạo (chỉ cần khi đăng ký lần đầu hoặc mất `/app/data/tailscale`) |
| `AUTOTIK_TS_TAGS` | Env | `tag:autotik-nf` |
| `AUTOTIK_TS_HOSTNAME` | Env | `autotik-lite` (service 2 đặt `autotik-lite-2`) |

3. Triển khai lại service. Trong **Logs**, kiểm tra có dòng:
   - `[Tailscale] Đã bật userspace exit node (ẩn địa chỉ · chặn LAN)`
   - `Proxy trình duyệt: bật (http · ẩn địa chỉ · fail-closed)`
4. Trong **Shell** của pod, chạy kiểm tra không in IP thô (tự nhận cổng `1056` khi bật `AUTOTIK_TS_ENABLED=1`):
   ```sh
   python main.py --check-proxy
   ```
   Kết quả mong đợi: `Proxy: OK (http · ẩn địa chỉ) · Khác IP trực tiếp: CÓ · Hash IP: ...`
5. Theo dõi RAM/CPU trong **Metrics** ít nhất vài chu kỳ. Ổn định mới lặp lại cho `autotik-lite-2`.

### Cách 2: Proxy HTTP có xác thực (`AUTOTIK_PROXY_URL`)

Nếu bạn đã dùng Tailscale gốc của Northflank (hoặc đặt proxy HTTP có mật khẩu ở PC, chỉ bind vào IP Tailscale `100.x.y.z` — **tuyệt đối không bind `0.0.0.0` và không mở cổng router**), chỉ cần đặt các biến sau (giữ `AUTOTIK_TS_ENABLED` tắt):

| Biến | Loại | Mô tả |
| --- | --- | --- |
| `AUTOTIK_PROXY_URL` | Secret | Dạng `http://host:port`, `https://host:port` hoặc `socks5://host:port` (không nhúng `user:pass@` vào URL) |
| `AUTOTIK_PROXY_USER` | Secret | Chỉ dành cho Playwright cục bộ. Docker từ chối cấu hình có thông tin đăng nhập riêng. |
| `AUTOTIK_PROXY_PASS` | Secret | Chỉ dành cho Playwright cục bộ |
| `AUTOTIK_PROXY_BYPASS` | Env | Mặc định để trống (fail-closed) |

### Thu hồi quyền và Rollback

- **Thu hồi khẩn cấp:** vào **Tailscale Admin Console → Machines** chọn `Disable`/`Remove` thiết bị `autotik-lite` / `autotik-lite-2`, hoặc thu hồi Auth Key tại **Settings → Keys**.
- **Rollback về cấu hình ban đầu:** đặt `AUTOTIK_TS_ENABLED=0` (hoặc xóa các biến `AUTOTIK_TS_*` và `AUTOTIK_PROXY_*`) trên Northflank rồi triển khai lại. Không cần xóa `/app/data`, thống kê ngày, Redis, Discord hay Telegram. Nếu muốn dừng vĩnh viễn Tailscale, có thể xóa riêng thư mục `/app/data/tailscale` trong Shell của pod.

---

## Liveness Check trên Northflank

Docker bật sẵn `AUTOTIK_HEARTBEAT=1`. Vòng lặp điều phối ghi nhịp vào `/tmp/autotik-heartbeat` trong từng container khoảng 15 giây một lần, kể cả khi đang chờ lịch hoặc tạm dừng tác vụ. Không cần volume, cổng mạng hay Telegram để kiểm tra. Mỗi lần chạy `--test` đều bỏ qua việc ghi nhịp.

Thiết lập lần lượt cho `autotik-lite` và `autotik-lite-2` theo [hướng dẫn của Northflank](https://northflank.com/docs/v1/application/observe/configure-health-checks).

1. Chờ pod mới chạy image có [heartbeat.py](./heartbeat.py). Trong **Logs** tìm `[Health] Heartbeat hoạt động`.
2. Mở **Shell** của pod đó và chạy `python /app/heartbeat.py`. Chỉ bật kiểm tra khi lệnh trả về `OK`. Nếu thiếu tệp Python, kiểm tra bản triển khai. Nếu thiếu nhịp, kiểm tra log khởi động, quyền ghi vào `/tmp` và biến `AUTOTIK_HEARTBEAT`.
3. Vào **More → Health checks → Add health check** hoặc **Observe → Health → Add health checks**. Chọn **Liveness**, giao thức **CMD**, nhập lệnh ở bước 2 vào ô **Command**. Giữ nguyên **CMD override** của dịch vụ.
4. Trong **Advanced**, nhập các giá trị đề xuất bên dưới rồi chọn **Save changes**. Vào **Observe → Health** của pod mới, chờ lần kiểm tra thành công đầu tiên trước khi làm tương tự cho dịch vụ còn lại.

| Mục | Giá trị |
| --- | --- |
| Initial delay | 60 giây |
| Interval | 30 giây |
| Timeout | 10 giây |
| Max failures | 3 |
| Success threshold (nếu hiển thị) | 1 |

Lệnh đọc thời điểm ghi bằng đồng hồ đơn điệu của hệ điều hành. Lệnh trả mã 0 khi nhịp còn mới, mã 1 nếu nhịp thiếu, hỏng, ở tương lai hoặc đã quá 90 giây. Với cấu hình trên, khi vòng lặp ngừng ghi, Northflank thường phát hiện 3 lần thất bại liên tiếp sau khoảng 150–180 giây tính từ nhịp cuối và bắt đầu khởi động lại container.

Nhịp cho biết vòng lặp điều phối còn chạy. Một trang riêng lẻ bị chậm hoặc Telegram mất kết nối vẫn có thể đi kèm kết quả `OK`. Theo dõi tiến độ từng tác vụ qua **Logs**. Khi có lỗi ghi nhịp, xem thông báo `[Health]` và **Events**. Nếu cần quay về image cũ chưa có lệnh kiểm tra, hãy gỡ Liveness Check trước để tránh khởi động lại liên tục.

---

## Discord và Telegram dự phòng

Mỗi dịch vụ sửa một bảng Discord riêng. Bảng hiển thị tiến độ, lỗi, lịch chạy, CPU, RAM, uptime và thống kê ngày. Viền xanh lá biểu thị đang chạy, xanh dương là chờ lịch, vàng là cảnh báo và đỏ là dừng hoặc báo lỗi. Cảnh báo tác vụ chậm và lỗi khiến ứng dụng thoát được gửi thành tin riêng.

### Bốn kênh Discord

| Kênh văn bản | Số webhook cho hai dịch vụ | Nội dung |
| --- | --- | --- |
| `#dashboard` | 2 riêng | Mỗi dịch vụ sửa một bảng gồm Follow, Likes, Views, thanh tiến độ, CPU, RAM, uptime và thống kê hôm nay. Discord hiển thị thời gian tương đối đến lượt tiếp theo. |
| `#alerts` | 1 dùng chung | Tác vụ chậm, lượt lỗi, yêu cầu xác minh, RAM cao và lỗi khiến ứng dụng phải thoát. |
| `#daily-report` | 1 dùng chung | Mỗi dịch vụ gửi một báo cáo của ngày hôm trước lúc 00:00 theo giờ tiến trình. Docker mặc định dùng giờ Việt Nam. |
| `#logs` | 1 dùng chung | Khởi động, đổi tác vụ, chờ lịch, trạng thái kết nối của bảng và dừng dịch vụ. Đây là bản tóm tắt, log đầy đủ vẫn nằm trên Northflank. |

### Thiết lập trên hai dịch vụ Northflank

1. Nếu đã có hai bảng trong `#dashboard`, giữ nguyên hai webhook và tin nhắn cũ. Nếu cài mới, tạo kênh này và hai webhook riêng, đặt tên theo tên dịch vụ.
2. Tạo thêm ba kênh văn bản theo bảng trên. Trong từng kênh, mở **Edit Channel → Integrations → Webhooks → New Webhook**, chọn đúng kênh, lưu và chọn **Copy Webhook URL**. Cần quyền **Manage Webhooks**. Dùng một URL khác nhau cho mỗi loại thông báo.
3. Mở **Northflank → Services → tên dịch vụ → Environment**. Chọn biến lúc chạy. Lưu các URL dưới dạng biến bí mật, nguyên dạng `https://discord.com/api/webhooks/…/…`. Không thêm tham số hoặc đưa URL vào Git, ảnh chụp hay tin nhắn. Nếu lộ, xóa webhook và tạo lại.
4. Điền các biến dưới đây. Ba dòng cuối dùng cùng giá trị tương ứng trên hai dịch vụ. Giữ nguyên `TG_BOT_TOKEN`, `TG_CHAT_ID`, cấu hình heartbeat và mỗi dịch vụ một instance.

| Biến | `autotik-lite` | `autotik-lite-2` |
| --- | --- | --- |
| `AUTOTIK_SITE` | `tikfollowers.com` | `tikfames.com` |
| `SERVICE_NAME` | `autotik-lite` | `autotik-lite-2` |
| `DISCORD_WEBHOOK_URL` | URL dashboard 1 | URL dashboard 2 |
| `DISCORD_ENABLED` | `1` | `1` |
| `TG_ENABLED` | `1` | `1` |
| `DISCORD_ALERTS_WEBHOOK_URL` | URL alerts | URL alerts |
| `DISCORD_DAILY_WEBHOOK_URL` | URL daily-report | URL daily-report |
| `DISCORD_LOGS_WEBHOOK_URL` | URL logs | URL logs |

5. Bấm **Save** và triển khai lần lượt từng dịch vụ. Chọn pod mới và tìm `[Discord] Kênh bổ sung alerts, daily, logs`. Dòng này xác nhận ứng dụng nhận đủ biến. Kiểm tra thêm tin khởi động của từng dịch vụ ở `#logs` và hai bảng có đúng tên miền ở `#dashboard`. Kênh cảnh báo có thể trống khi dịch vụ chạy bình thường.
6. Trên điện thoại, bật thông báo cho Discord và chọn **All Messages** cho `#alerts`. Bảng, nhật ký và tổng kết gửi im lặng. Webhook không gắn thẻ người dùng.

### Cách đọc cảnh báo và báo cáo

- RAM đạt ít nhất 90% trong ba mẫu liên tiếp cách nhau khoảng 30 giây sẽ phát một cảnh báo. Khi RAM giảm dưới 85%, hệ thống cho phép cảnh báo đợt mới. Không tính phần trăm khi chỉ có RSS. Thanh màu hiển thị theo các nấc 10%. CPU và RAM cao trong một mẫu riêng lẻ chưa chứng minh dịch vụ bị treo.
- Mỗi 30 giây ứng dụng kiểm tra trạng thái lượt lỗi và thay đổi hoạt động. Trạng thái ngắn giữa hai lần kiểm tra có thể chỉ xuất hiện trong log Northflank. Tiến trình bị tắt đột ngột có thể không gửi kịp thông báo.
- Báo cáo lấy số liệu từ `daily.json`. Nếu dịch vụ khởi động muộn, nó kiểm tra lại ngày hôm qua. Không có dữ liệu thì không gửi. Sau khi gửi thành công, ứng dụng lưu ngày trong `discord_report_sent.json` để hạn chế gửi lại khi restart. Gắn volume riêng cho từng dịch vụ tại `/app/data` để giữ dữ liệu qua lần thay pod.
- Ba webhook bổ sung là tùy chọn. Nếu thiếu URL cảnh báo, các cảnh báo Cloudflare, tác vụ chậm và lỗi dừng đi qua webhook chính. Nếu thiếu URL báo cáo hoặc nhật ký, ứng dụng bỏ qua kênh tương ứng. URL sai định dạng hoặc trùng webhook khác trong cùng dịch vụ cũng được bỏ qua.
- Mỗi webhook có thời hạn thử lại riêng. Telegram dự phòng cho bảng, cảnh báo chậm và lỗi dừng. Nhật ký, báo cáo ngày, cảnh báo RAM, xác minh và lượt lỗi chỉ đi qua kênh Discord tương ứng.

### Chọn kênh và xử lý lỗi

| `DISCORD_ENABLED` | `TG_ENABLED` | Hoạt động khi có đủ cấu hình |
| --- | --- | --- |
| 1 | 1 | Discord chính, Telegram dự phòng |
| 1 | 0 | Chỉ Discord |
| 0 | 1 | Chỉ Telegram |
| 0 | 0 | Chỉ theo dõi qua log và Health |

- Nếu chưa đặt công tắc, Discord tự bật khi có URL hợp lệ. Telegram tiếp tục hoạt động khi đủ token và chat ID. `TG_STALL_MINUTES` vẫn điều chỉnh cảnh báo chậm cho cả hai kênh.
- Khi Discord hoạt động, bảng Telegram cũ giữ nguyên mốc cập nhật cuối. Nếu Discord mất kết nối hoặc trả lỗi, ứng dụng thử chuyển sang Telegram nếu được bật và đã hết giới hạn. Khi Discord phục hồi, bảng chính nhận trạng thái mới nhất và Telegram trở lại dự phòng. Không phát lại toàn bộ lịch sử. Nếu cả hai đều bị giới hạn, xem **Logs** trong lúc chờ.
- Discord chờ theo `retry_after` khi gặp HTTP 429. Lỗi mạng thường chờ 60 giây. Với 401, 403 hoặc webhook không tồn tại, kiểm tra URL và quyền, ứng dụng thử lại sau 5 phút. Nếu xóa riêng tin dashboard, ứng dụng có thể tạo bảng mới sau 15 giây.
- Tệp `/app/data/discord_dashboard.json` giữ ID bảng, dấu nhận diện webhook và thời hạn thử lại. Gắn volume riêng cho mỗi dịch vụ nếu muốn giữ dữ liệu khi thay pod. Mất tệp có thể tạo thêm bảng. Khi cả tiến trình dừng đột ngột, ứng dụng có thể không kịp gửi thông báo.

## Theo dõi qua Telegram

Khi Telegram được dùng, mỗi dịch vụ tạo một bảng điều khiển trong chat, sau đó sửa cùng tin nhắn để hiển thị tiến độ, số xác nhận, lỗi và lịch chờ. Nếu không dùng bot, hãy đặt `TG_ENABLED=0`.

| Biến | Cách dùng |
| --- | --- |
| `TG_BOT_TOKEN` | Token bot từ `@BotFather`. Đặt trong phần biến bí mật của dịch vụ. |
| `TG_CHAT_ID` | ID chat cá nhân hoặc nhóm nhận bảng. Với chat cá nhân, mở bot và nhấn **Start** trước. |
| `TG_STALL_MINUTES` | Ngưỡng cảnh báo tác vụ chậm, mặc định 30 phút. Đặt 0 để tắt. |
| `SERVICE_NAME` | Tên hiển thị tùy chọn, mặc định lấy `AUTOTIK_SITE` rồi đến `AutoTik`. |

Nếu thiếu một biến Telegram hoặc giá trị chỉ gồm khoảng trắng, ứng dụng bỏ qua Telegram và tiếp tục chạy. Nếu bot báo lỗi, xem log `[TG]` trên dịch vụ. Không chia sẻ token hay ảnh chụp biến môi trường.

### Cảnh báo tác vụ chậm

Ứng dụng theo dõi từng cặp website và tác vụ riêng. Mặc định, nếu đã đến lượt mà không có tiến triển mới trong **30 phút**, bot gửi một tin có thông báo và ghi tên tác vụ trên bảng. Các tác vụ chậm cùng lúc được gộp vào một tin. Dùng `TG_STALL_MINUTES` để đổi ngưỡng theo phút, từ 1 đến 1440. Đặt `0` để tắt riêng cảnh báo này. Nếu biến trống hoặc sai, ứng dụng dùng 30 phút.

- Tác vụ tạm dừng hoặc chưa đến hạn không bị cảnh báo. Đồng hồ web và lịch chung Redis đặt lại mốc theo dõi về giờ đến lượt. Khoảng hẹn ngắn để thử lại sau lỗi chỉ hoãn gửi đến lần chạy tiếp theo.
- Khi quét, chọn tài khoản, gửi hoặc chờ web xác nhận, một bước mới hoặc phần trăm cao hơn trong bước đó được tính là tiến triển. Tải lại và lặp lại mốc cũ không tự xóa cảnh báo. Có thêm xác nhận sẽ bắt đầu chu kỳ theo dõi mới.
- Bot chỉ báo một lần cho mỗi đợt chậm đã gửi thành công. Các lần gửi cảnh báo cách nhau ít nhất 60 giây. Khi Telegram báo giới hạn, ứng dụng vẫn tuân thủ thời gian chờ của Telegram. Mốc cảnh báo nằm trong RAM và bắt đầu lại khi khởi động tiến trình.
- Cảnh báo chỉ phục vụ theo dõi. Ứng dụng giữ nguyên lịch xử lý. Nếu cả tiến trình treo thì bot cũng có thể dừng, khi đó [Liveness Check](#liveness-check-trên-northflank) đảm nhiệm việc phát hiện.

### Tài nguyên và thống kê ngày

Ví dụ một phần bảng Telegram với số liệu minh họa cho **một dịch vụ**.

```text
CPU 50% · RAM 352/512 MiB · Uptime 3h12m
Hôm nay · OK 14 · Lỗi bước 6 · Lượt lỗi 1
Popup chặn 2 · Sau OK 3 · Restart 0
```

- **CPU** là mức dùng trung bình giữa hai lần lấy mẫu so với hạn mức CPU của nhóm tiến trình Linux (cgroup). Ví dụ 0,1 vCPU trên gói 0,2 vCPU tương ứng 50%. Nếu không có hạn mức, bảng hiển thị số vCPU sử dụng. Mẫu đầu chưa đủ dữ liệu để tính CPU.
- **RAM** tính theo MiB, gồm cả Chromium và bộ nhớ đệm mà cgroup ghi nhận. Số liệu có thể khác biểu đồ Northflank. Ứng dụng lấy mẫu khi cập nhật bảng, cách nhau ít nhất 15 giây. Dấu `—` cho biết chưa có số đo hoặc môi trường thiếu tệp cgroup cần thiết. **Uptime** là thời gian chạy của phiên điều phối hiện tại.
- Nếu ứng dụng phát hiện cgroup dùng chung hoặc không đọc được danh sách tiến trình của nhóm, trên Linux bảng sẽ ghi **Tiến trình** và đo Python cùng các tiến trình con. CPU khi đó được tính bằng vCPU. RAM là tổng RSS ước tính, có thể tính trùng các trang bộ nhớ dùng chung. Khi cần kiểm tra hạn mức hoặc tình trạng thiếu RAM, đối chiếu **Metrics** và **Events** trong Northflank.
- **Tổng OK** và **Lỗi bước** bên cạnh từng tác vụ vẫn là bộ đếm tích lũy của script. Mục **Hôm nay** chỉ cộng các lần tăng quan sát được trong từng lượt từ khi bật bản này. Giá trị đầu tiên là mốc so sánh. Một lần thử lại có thể làm tăng lỗi bước rồi vẫn nhận được OK. **Lượt lỗi** chỉ tính lượt kết thúc lỗi khi không có xác nhận, lịch web hoặc popup chặn. Mỗi popup chặn hoặc popup sau xác nhận được tính riêng theo lượt.
- **Restart** đếm số lần tiến trình khởi động lại với cùng tệp `data/daily.json`, bao gồm cả triển khai lại. Lần đầu tạo tệp có giá trị 0. Số này có thể khác bộ đếm restart của pod trong Northflank.
- Tệp `data/daily.json` lưu tối đa 14 ngày có bản ghi, gồm tổng restart và số liệu từng tác vụ. Ngày tính theo múi giờ tiến trình, mặc định trong Docker là giờ Việt Nam. Các số liệu trong ngày được cộng theo website và tác vụ kể cả khi thay đổi mục tiêu. Ứng dụng vẫn lưu khi không bật Telegram. Muốn giữ lịch sử qua thay pod, cần một volume riêng cho mỗi dịch vụ tại `/app/data`. Nếu tệp mất, thống kê bắt đầu lại.

Để xem lịch sử trong **Shell** của dịch vụ, chạy `python -m json.tool /app/data/daily.json`.

### Nhịp cập nhật và khởi động lại

| Tình huống | Cách cập nhật bảng |
| --- | --- |
| Có tác vụ đang chạy hoặc vừa kết thúc | Kiểm tra sau 30 giây. Gộp các thay đổi tiến độ trong khoảng đó. |
| Tất cả tác vụ đang chờ | Kiểm tra sau 120 giây. Nếu có tác vụ bắt đầu, chuyển về nhịp 30 giây. |
| Chỉ thay đổi thời gian còn lại, CPU, RAM hoặc uptime | Làm mới sau khoảng 5 phút kể từ lần gửi thành công. Đồng hồ trên bảng tính tại dòng **Cập nhật**. |
| Gửi hoặc sửa tin nhắn | Hai lần gọi cách nhau ít nhất 15 giây trong mỗi tiến trình, kể cả cảnh báo và tạo lại bảng đã xóa. |

- Mỗi dịch vụ có một vòng cập nhật riêng. Hai dịch vụ dùng cùng bot và chat có thể cùng bị Telegram giới hạn. Mốc 15 giây áp dụng riêng cho từng tiến trình. Redis điều phối tác vụ, hai tiến trình vẫn quản lý lịch Telegram riêng.
- Bảng được gửi im lặng. Khi ứng dụng phải thoát vì lỗi đã xử lý, bot có thể gửi cảnh báo riêng. Khi dừng bình thường, ứng dụng dành tối đa 23 giây để hoàn tất lần gửi đang chạy và sửa tin đã biết thành **Đã dừng**. Nếu đang bị giới hạn, ứng dụng bỏ qua lần sửa cuối và thoát. Không tạo bảng mới chỉ để báo dừng.
- Tệp `tg_dashboard.json` giữ ID tin nhắn. Nếu mất tệp, đổi chat hoặc xóa tin, bot có thể tạo bảng mới. Log `Không lưu được ID` cho biết cần kiểm tra quyền ghi.

### Khi Telegram báo HTTP 429

1. Mở **Logs** trên từng dịch vụ, chọn đúng pod đang chạy và lọc `[TG]`. Dòng `HTTP 429` ghi tên lệnh, số giây chờ và thời điểm được thử lại kèm múi giờ. Ví dụ, nếu Telegram trả về `retry_after=36489`, ứng dụng chờ 36.490 giây, gồm một giây dự phòng. Nếu phản hồi thiếu thời hạn hợp lệ, ứng dụng chờ 61 giây.
2. Giữ dịch vụ chạy. Trong thời gian chờ, ứng dụng ngừng gửi và sửa tin nhắn Telegram, kể cả cảnh báo. Sáu tác vụ và Liveness Check vẫn hoạt động theo lịch riêng. Không cần gửi tin thử hoặc khởi động lại để kiểm tra giới hạn.
3. Hết hạn, nếu cần dùng Telegram, bot tự thử gửi trạng thái mới nhất hoặc sửa bảng đã có. Nếu lại gặp 429, bot lưu thời hạn mới. Chỉ khi Telegram chấp nhận cập nhật hoặc xác nhận nội dung đã trùng, log mới hiện `[TG] Đã phục hồi sau HTTP 429` và ứng dụng xóa tệp chờ.

Mỗi dịch vụ lưu thời hạn trong `/app/data/tg_cooldown.json` cùng mã băm nhận diện cặp bot và chat. Tệp không chứa token hoặc ID chat dạng rõ. Khi khởi động lại với cùng cấu hình, log `[TG] Khôi phục mốc chờ HTTP 429` cho biết thời gian còn lại. Nếu không ghi được tệp, tiến trình hiện tại vẫn tuân thủ thời hạn trong RAM và ghi cảnh báo.

**Trên Northflank**, gắn volume bền vững **riêng** vào `/app/data` của từng dịch vụ và cho UID `10001` quyền ghi để giữ hai tệp qua các lần thay pod. Nếu chỉ dùng ổ tạm, pod mới có thể mất cả ID và thời hạn. Bản cũ chỉ lưu thời hạn trong RAM nên lần nâng cấp đầu có thể cần nhận thêm một phản hồi 429 để lưu mốc chờ. Không cần thêm biến môi trường.

---

## Cấu hình

Mẫu cấu hình trong [config.json](./config.json):

```json
{
  "username": "ten_cua_ban",
  "video": "https://www.tiktok.com/@ten_cua_ban/video/1234567890123456789",
  "max_pages": 1,
  "browser": "chromium",
  "services": ["follow", "likes", "views"],
  "sites": ["tikfollowers.com", "tikfames.com"]
}
```

- `username`: dùng cho `follow`, viết thường và bỏ dấu `@`.
- `video`: dùng cho `likes` và `views`, dùng liên kết đầy đủ và bỏ phần từ dấu `?` trở đi. Chương trình kiểm tra hợp lệ cả hai trường ngay cả khi chỉ bật một tác vụ.
- `sites` và `services`: phải có ít nhất một phần tử. Nếu đặt `AUTOTIK_SITE`, giá trị phải nằm trong `sites`.
- `max_pages`: nhận `1` hoặc `2` (hai trang chỉ chạy song song trên hai website khác nhau).
- `browser`: dùng `chromium` trong Docker hoặc `msedge` trên máy đã cài Edge.

### Phối hợp nhiều tiến trình với Redis

Mặc định mỗi tiến trình dùng lịch cục bộ. Nếu nhiều tiến trình cùng nhận một mục tiêu, website và tác vụ, cần dùng chung một cơ sở dữ liệu Redis hỗ trợ Lua:

1. Dừng các phiên chạy trùng và đợi hết thời gian chờ cũ (lịch cục bộ không tự đồng bộ sang Redis).
2. Đặt biến bí mật `AUTOTIK_REDIS_URL` (ưu tiên TLS `rediss://`, bật lưu bền vững và tránh tự xóa khóa khi thiếu bộ nhớ). Dự án không tự khởi tạo Redis.
3. Khởi động lại và kiểm tra dòng `Lịch chung Redis` trong log. Nếu đã cấu hình `AUTOTIK_REDIS_URL` mà kết nối thất bại, ứng dụng sẽ dừng để tránh chạy trùng.

Redis chỉ quản lý khóa và thời gian chờ. Hồ sơ trình duyệt, số lần xác nhận và trạng thái tạm dừng vẫn thuộc từng tiến trình. Xem thêm tại [coordinator.py](./coordinator.py).

---

## AdBlock

Đặt `AUTOTIK_ADBLOCK` trong **Environment** của Northflank hoặc môi trường Docker Compose.

| Giá trị | Phạm vi |
| --- | --- |
| `safe` (mặc định) | Danh sách tên miền quảng cáo cơ bản và các tên miền con. |
| `strict` | Mở rộng danh sách. Một số tài nguyên hợp lệ có thể bị ảnh hưởng. |
| `off` | Tắt bộ lọc của ứng dụng. |

Bộ lọc dùng quy tắc của Chromium để cho phép trình duyệt tận dụng cache HTTP. AdBlock chỉ đóng tab con có địa chỉ thuộc danh sách chặn. Log chỉ ghi tên miền khớp. Hộp thoại nằm trong nội dung trang được xử lý riêng theo [quy tắc popup](#chẩn-đoán-popup). Không có chức năng tự xem quảng cáo hay tự giải xác minh.

## Đọc log

| Dấu hiệu | Cách hiểu và kiểm tra |
| --- | --- |
| `Running 1/1`, CI/CD thành công | Tiến trình đã khởi động hoặc bản dựng đã đạt. Xem log từng tác vụ để biết kết quả thực tế. |
| `Đang quét video 97%` / `Chờ phản hồi` | Trang vẫn đang xử lý. Kể cả `100%` cũng chưa đủ để xác nhận thành công. |
| `Xác nhận 0` | Chưa ghi nhận lượt thành công nào trong dữ liệu hiện có của tác vụ và mục tiêu này. |
| `Xác nhận` tăng | Website báo thêm một lượt thành công (không đo trực tiếp biến động trên TikTok). |
| `Chờ lượt tiếp theo` | Đã lưu mốc đến hạn và nhường trang. Xem trường `next` trong `data/status.json` khi không có log mới. |
| `Xác minh / Popup, nhường lượt · 120s` | Chỉ tác vụ gặp popup bị hẹn lại. Tác vụ khác vẫn chạy bình thường nếu đến hạn. |
| `Web yêu cầu xác minh` | Trang hiện yêu cầu hoàn tất kiểm tra bảo mật. Nếu chưa có xác nhận hoặc lịch từ web, tác vụ nhường trang và hẹn kiểm tra lại sau 15 phút. |
| `Tìm kiếm quá 45s, nhường lượt` | Biểu mẫu vẫn hiện và chưa có kết quả. Chế độ nền nhường trang và hẹn lại sau 120 giây nếu chưa có lịch. |
| `Lỗi bước tạm thời` | Số lỗi bước vừa tăng. Chờ kết quả cuối lượt trước khi kết luận. |
| `Lượt lỗi` | Lượt kết thúc do lỗi, ví dụ hết thời gian hoặc trang không phản hồi. |
| `Popup chặn lượt` | Xuất hiện hộp thoại hoặc thông báo xác minh ngay trên trang khi chưa có xác nhận mới hay lịch web. |
| `Popup sau xác nhận` | Đã thấy số xác nhận tăng trong lượt này trước hoặc cùng lúc phát hiện popup. Giữ nguyên lịch đã nhận. |
| `Lỗi chọn` hoặc `Lỗi tải` lặp lại | Kiểm tra tệp gần nhất (ví dụ `data/tikfames.com-likes.json`) để xem tối đa 100 sự kiện. |
| `[TG] Lỗi HTTP` / `[TG] Không gửi được` | Lỗi kết nối tới Telegram API (kiểm tra lại `TG_BOT_TOKEN`, `TG_CHAT_ID` hoặc mạng). Không ảnh hưởng luồng chạy chính. |

### Giới hạn log và chẩn đoán

- Hàm ghi log của ứng dụng xuất tối đa 120 dòng mỗi 60 giây, tối đa 1.024 byte nội dung mỗi dòng. Khi vượt ngưỡng, dòng tiếp theo cho biết số dòng đã bỏ qua. Northflank quản lý thời gian lưu log trên nền tảng.
- Với Docker Compose, mỗi container dùng trình ghi `json-file` với tối đa 3 tệp, xoay tệp ở 5 MB. Cấu hình này áp dụng khi Compose tạo container mới.
- Ứng dụng chỉ giữ bản chẩn đoán gần nhất cho từng cặp website và tác vụ. Bản trạng thái chi tiết tối đa 64 KiB và 100 sự kiện, ưu tiên sự kiện mới. Mỗi tệp popup tối đa 4 KiB. Khi khởi động và định kỳ mỗi giờ, ứng dụng dọn tệp chẩn đoán quá 7 ngày hoặc vượt giới hạn, kể cả tệp tạm tương ứng.
- Phạm vi dọn chỉ gồm tên tệp chẩn đoán đã biết trong `data/` và `data/popups/`. Lịch `status.json`, tệp Telegram, thống kê ngày và hồ sơ Chromium được giữ riêng. Giới hạn này không đặt hạn mức cho toàn bộ volume.

### Quy tắc thời gian chờ

- Đồng hồ website (từ 1 giây đến 24 giờ) được cộng thêm 2 giây dự phòng; mốc đã lưu vẫn giữ hiệu lực ngay cả khi đồng hồ biến mất.
- Nếu trang không có trạng thái nhận diện được quá 20 giây (`Trang đứng yên không rõ trạng thái`), ứng dụng tải lại ngay mà không đợi đủ 10 lỗi liên tiếp. Log `Đã tải lại trang · Tổng … · Trong lượt …` phân biệt tổng tích lũy và số lần của lượt hiện tại.
- Giới hạn mỗi lượt là **720 giây** tổng thời gian, hoặc **120 giây** chưa có tiến triển mới. Chỉ bước mới, tỷ lệ cao hơn trong cùng bước hoặc số xác nhận tăng mới được tính. Số lỗi tăng, tải lại và quét lại đến mức cũ không kéo dài giới hạn này. Ở chế độ nền, bước chọn tài khoản có giới hạn cộng dồn **120 giây** qua các lần tải lại.
- Sau **3 lần tải lại trong cùng một lượt chạy nền**, tác vụ nhường trang cho việc khác. Nếu chưa có lịch của website, ứng dụng hẹn lại sau 120 giây. Chế độ `--show` giữ thao tác tải lại thủ công.
- Khi gặp popup ở chế độ nền, tác vụ nhường lượt ngay và giữ lịch có sẵn từ website (nếu chưa có lịch, mặc định hẹn lại sau **120 giây**, riêng yêu cầu xác minh rõ ràng trước xác nhận là **15 phút**).
- Trạng thái tạm dừng được lưu qua các lần khởi động lại nếu giữ nguyên thư mục `data/`. Dùng `--show` với cùng thư mục để tiếp tục thủ công.

---

## Chờ Cloudflare

Áp dụng cho Follow, Likes, Views trên cả TikFollowers và TikFames khi chạy bằng Python hoặc Docker. Không cần thêm biến môi trường hay sửa Liveness Check. Ứng dụng quan sát giao diện hiển thị, không bấm ô xác minh, không đọc mã phản hồi Turnstile và không gửi nội dung khung xác minh lên Discord.

| Trạng thái | Cách xử lý |
| --- | --- |
| `Chờ Cloudflare` | Tạm dừng thao tác và tải lại tự động. Thời gian chờ này không trừ vào giới hạn tìm kiếm 45 giây. |
| Khung báo thành công hoặc trang bỏ khung | Đọc lại trang và tiếp tục ở bước hiện tại. Nếu khung biến mất, ứng dụng chờ thêm 1,5 giây để tránh thao tác khi trang đang thay khung. Kết quả xác minh không được tính là lượt OK. |
| `Cloudflare cần xác minh` | Khi thấy ô xác minh hoặc lời nhắc xác minh thủ công, ứng dụng báo Discord kèm tên dịch vụ và tác vụ. |
| `Chờ Cloudflare quá 90s` | Chưa xác định được kết quả. Cảnh báo này tách riêng với yêu cầu thao tác thủ công. |

Trong chế độ nền trên Northflank, nếu cần xác minh thủ công hoặc đã chờ 90 giây, tác vụ nhường trang và hẹn kiểm tra lại sau 15 phút. Lịch đã nhận từ website vẫn được ưu tiên. Những tác vụ khác tiếp tục theo lịch. Discord dùng `DISCORD_ALERTS_WEBHOOK_URL` nếu đã cấu hình, nếu thiếu thì gửi cảnh báo Cloudflare bằng `DISCORD_WEBHOOK_URL`. Bật **All Messages** cho kênh nhận cảnh báo. Ứng dụng tránh báo lặp cho cùng tác vụ khi trạng thái chưa được giải quyết trong cùng tiến trình.

Nếu cần thao tác trực tiếp, dùng chế độ `python main.py --show` trên máy có màn hình. Ứng dụng giữ trang để bạn xử lý trong giới hạn 720 giây của lượt. Xác minh ở trình duyệt cá nhân không xác minh thay cho phiên Northflank. Khi website liên tục yêu cầu thao tác thủ công, dịch vụ nền có thể chưa hoàn thành được lượt.

## Chẩn đoán popup

Tìm `[POPUP]` trong **Logs**. Dòng `Có hộp thoại` cho biết có hộp thoại xuất hiện trên trang. Dòng `Không thấy hộp thoại · Cụm chữ trên trang = security check` chỉ báo có cụm chữ trùng khớp, chưa đủ để kết luận IP bị chặn.

Khi Follow, Likes hoặc Views vẫn hiện biểu mẫu sau lần tìm đầu tiên, ứng dụng chờ tối đa 45 giây để trang phản hồi. Chế độ nền không bấm tìm lại chỉ vì biểu mẫu cũ vẫn hiện. Nếu trang chuyển sang bước khác trong lúc chờ, ứng dụng xử lý trạng thái mới ngay.

Khi thấy đúng câu `Please complete the security check`, log ghi thêm `Web yêu cầu xác minh` kể cả khi không có hộp thoại. Kiểm tra trực tiếp trên website. Ứng dụng không giải xác minh và không tính lượt này thành công. Một phiên trình duyệt trên máy cá nhân có thể khác phiên đang chạy trên Northflank. Khi cần thao tác thủ công tại máy chạy ứng dụng, dùng `python main.py --show` với cùng thư mục dữ liệu sau khi dừng tiến trình chạy nền, trên máy có giao diện đồ họa.

Với webhook `#alerts`, ứng dụng báo một lần cho mỗi tác vụ đang cần xác minh và không lặp lại khi trạng thái đó còn tiếp diễn. Các tác vụ khác vẫn được xử lý theo lịch. Không cần thay đổi heartbeat hoặc webhook.

Trong **Shell** của dịch vụ Northflank, đọc bản ghi gần nhất của từng tác vụ bằng lệnh:

```sh
cat /app/data/popups/*.json
```

Kiểm tra các trường `time`, `task`, `reason` và `excerpt`. Ví dụ, cụm `Unlock more content` kèm `View a short ad` cho thấy trang yêu cầu xem quảng cáo để tiếp tục. Mỗi cặp website và tác vụ chỉ lưu bản mới nhất. Đoạn trích tối đa 180 ký tự và tự ẩn khi gặp biểu mẫu hoặc nội dung nhạy cảm. Ứng dụng không chụp màn hình.

---

## Kiểm thử

Từ thư mục gốc, sau khi cài các gói trong [requirements.txt](./requirements.txt) và Chromium của Playwright:

```sh
python main.py --test
python -m unittest discover -s tests -v
```

- Lệnh đầu chạy trên trang mô phỏng với thư mục tạm, không gửi yêu cầu thật tới website và không gửi tin nhắn Telegram hay Discord.
- Lệnh thứ hai chạy [bộ kiểm thử](./tests). Bài tích hợp Redis cần biến `TEST_REDIS_URL` trỏ tới cơ sở dữ liệu thử nghiệm riêng.

Bộ kiểm thử có **129 bài** khi bật Redis thử nghiệm. [Kiểm thử Cloudflare](./tests/test_cloudflare.py) dùng các khung mô phỏng ngoại tuyến để kiểm tra việc tạm dừng, tiếp tục, hết giờ, giữ lịch và chờ người dùng xác minh. [Kiểm thử xác minh](./tests/test_verification.py) mô phỏng phản hồi chậm, yêu cầu bảo mật trên sáu biểu mẫu và việc giữ lịch đã nhận. [Kiểm thử bốn kênh](./tests/test_channels.py) kiểm tra bố cục, phân luồng, giới hạn riêng, cảnh báo RAM và báo cáo qua nửa đêm. [Kiểm thử Discord](./tests/test_discord.py) dùng webhook giả lập để kiểm tra chuyển kênh, giới hạn API, phục hồi và tạo lại bảng. [Các bài kiểm tra Telegram](./tests/test_telegram_limits.py) giả lập chờ hơn 10 tiếng, khởi động lại, lỗi 429 liên tiếp, mất mạng, lỗi lưu tệp và phục hồi. Các bài kiểm tra bao gồm nhường lượt, lưu thời hạn, khôi phục trạng thái, đồng bộ Redis, heartbeat của vòng lặp điều phối, Telegram giả lập, cảnh báo, đọc cgroup, thống kê qua nửa đêm, giới hạn dữ liệu và kiểm tra cache bằng Chromium trên máy cục bộ. `--test` dùng trình mô phỏng riêng và tắt AdBlock. Kết quả ngoại tuyến không đo giới hạn CPU, RAM hay hoạt động của trang thật.

### Kiểm thử giao diện bằng SeleniumBase

[Bộ kiểm tra SeleniumBase](qa/sb_smoke.py) dùng trình duyệt Chrome hoặc Chromium qua WebDriver để kiểm tra chéo mã ghép từ `main.jobs()`. Đây là bộ thử tùy chọn cho máy phát triển. Container Northflank chạy SeleniumBase trực tiếp với các gói trong `requirements-server.txt`.

Từ thư mục gốc, tạo môi trường riêng với Python 3.12 và cài [các gói kiểm thử](qa/requirements.txt).

```sh
python -m venv .venv-sb
```

Kích hoạt bằng `.\.venv-sb\Scripts\Activate.ps1` trong PowerShell hoặc `source .venv-sb/bin/activate` trên Linux, sau đó chạy

```sh
python -m pip install -r qa/requirements.txt
python -m pytest qa/sb_smoke.py --headless -q --html=seleniumbase.html --self-contained-html
```

Máy cần có Chrome hoặc Chromium. Nếu dùng Chromium trên Debian, thêm `--binary-location=/usr/bin/chromium` vào lệnh pytest. Khi chạy lần đầu, SeleniumBase có thể tải ChromeDriver. Để chuẩn bị cho máy ngoại tuyến, cài trước driver khớp phiên bản trình duyệt và thêm vào PATH.

Mở `seleniumbase.html` để xem kết quả từng trường hợp. Lọc bằng `-k notification`, `-k timer` hoặc `-k web_mode` nếu cần kiểm tra riêng.

| Số bài | Hành vi được kiểm tra |
| --- | --- |
| 6 | Thay phần tử đếm ngược trên cả ba tác vụ và hai tên miền mô phỏng |
| 4 | Giữ nguyên hộp thoại khác, chờ nút được bật rồi chọn đúng “Not now” trong lời mời thông báo của Likes và Followers |
| 9 | Kiểm tra CSS của ba chế độ trên ba tác vụ, bao gồm việc Views giữ giao diện gốc |

Bộ thử chỉ mở trang tạm trên `127.0.0.1` và truyền URL mô phỏng vào mã JavaScript trong phạm vi kiểm thử. Trang chặn kết nối ra ngoài bằng Content Security Policy. Các bài thử dùng dữ liệu giả và không cần tài khoản, Redis, proxy hoặc webhook. Kết quả chỉ xác nhận hành vi trên trang mẫu. Kiểm tra triển khai, mạng và giới hạn tài nguyên cần thực hiện riêng.

Tham khảo [SeleniumBase](https://github.com/seleniumbase/SeleniumBase) và [tài liệu chạy pytest](https://seleniumbase.io/help_docs/customizing_test_runs/).

### Dùng script riêng

Khi chạy qua Python hoặc Docker, ứng dụng tự ghép mã từ [shared.js](./scripts/shared.js) vào ba script. Nếu cần tệp độc lập cho trình quản lý userscript, chạy lệnh sau từ thư mục gốc.

```sh
python scripts/bundle.py
```

Dùng `dist/follow.user.js`, `dist/likes.user.js` và `dist/views.user.js`. Các tệp trong `scripts/` là mã nguồn cần ghép. Không mở đồng thời nhiều phiên với cùng mục tiêu nếu chưa có lịch chung.

---

## Docker Compose

Dùng [compose.yaml](./compose.yaml) khi chạy trên máy cá nhân hoặc VPS. Kiểm tra các phiên đang chạy trước khi khởi động thêm bản mới:

```sh
docker compose up -d --build
docker compose ps
docker compose logs -f --tail=100
```

Compose chuyển các biến tùy chọn `AUTOTIK_SITE`, `AUTOTIK_ADBLOCK`, `AUTOTIK_WEB_MODE`, `AUTOTIK_PROXY_URL`, `AUTOTIK_PROXY_USER`, `AUTOTIK_PROXY_PASS`, `AUTOTIK_PROXY_BYPASS`, `AUTOTIK_TS_ENABLED`, `AUTOTIK_TS_AUTHKEY`, `AUTOTIK_TS_EXIT_NODE`, `AUTOTIK_TS_TAGS`, `AUTOTIK_TS_HOSTNAME`, `AUTOTIK_TS_HTTP_PORT`, `AUTOTIK_TS_SOCKS_PORT`, `AUTOTIK_REDIS_URL`, `SERVICE_NAME`, `DISCORD_WEBHOOK_URL`, `DISCORD_ALERTS_WEBHOOK_URL`, `DISCORD_DAILY_WEBHOOK_URL`, `DISCORD_LOGS_WEBHOOK_URL`, `DISCORD_ENABLED`, `TG_ENABLED`, `TG_STALL_MINUTES`, `TG_BOT_TOKEN` và `TG_CHAT_ID` từ môi trường hoặc tệp `.env` cục bộ. Sau khi sửa biến, chạy `docker compose up -d --force-recreate`. Không đưa `.env` vào Git.

Nhấn `Ctrl+C` để thoát màn hình log. Container vẫn chạy nền. Dùng hai lệnh sau để kiểm tra popup gần đây.

```sh
docker compose logs --since=30m | grep -F '[POPUP]'
docker compose exec -T autotikl sh -c 'cat /app/data/popups/*.json'
```

Compose gắn `config.json` ở chế độ chỉ đọc và lưu `/app/data` trong volume `state`. Dùng `docker compose restart` sau khi sửa `config.json`, `docker compose stop` để tạm dừng và `docker compose start` để chạy lại. Tránh `docker compose down -v` nếu cần giữ dữ liệu.

> **Lưu ý với Azure:** Nếu ngừng sử dụng, hãy dừng container rồi chọn **Stop** trên Azure Portal và xác nhận trạng thái **Stopped (deallocated)**. Ổ đĩa và địa chỉ IP công cộng vẫn có thể phát sinh chi phí.

---

## Windows

Yêu cầu Python 3.10 trở lên. Các tệp thao tác nhanh nằm tại thư mục gốc:

1. Chạy [1-Cai-dat.bat](./1-Cai-dat.bat) để cài môi trường và đợi kiểm thử báo `PASS`.
2. Chạy [2-Chay.bat](./2-Chay.bat) để khởi động và giữ cửa sổ log mở.
3. Chạy [3-Dung.bat](./3-Dung.bat) hoặc nhấn `Ctrl+C` để dừng. Đợi tiến trình thoát hẳn trước khi mở phiên mới.

[Xem-trinh-duyet.bat](./Xem-trinh-duyet.bat) mở giao diện trình duyệt và **thực hiện tác vụ thật**. Để chỉ kiểm thử ngoại tuyến, chạy `.\.venv\Scripts\python.exe main.py --test` trong PowerShell.

---

Chỉ sử dụng với tài khoản và nội dung bạn được phép quản lý, tuân thủ điều khoản của các nền tảng. Giữ bí mật thư mục `data/`, `TG_BOT_TOKEN`, `DISCORD_WEBHOOK_URL`, khóa SSH và chuỗi kết nối Redis.

**nhtzxje** · [@nhtrung711](https://github.com/nhtrung711)
