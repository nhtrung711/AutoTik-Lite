# AutoTik-Lite

AutoTik-Lite dùng Python 3.10+ và Playwright để quản lý ba tác vụ `follow`, `likes` và `views` trên **TikFollowers** và **TikFames**. Mỗi cặp website và tác vụ có lịch chạy riêng. Với `max_pages = 1`, mỗi tiến trình chỉ mở một trang tại một thời điểm và tự đóng trình duyệt khi tất cả tác vụ đang chờ để tiết kiệm RAM.

[Northflank](#northflank) · [Theo dõi qua Telegram](#theo-dõi-qua-telegram) · [Cấu hình](#cấu-hình) · [Đọc log](#đọc-log) · [Chẩn đoán popup](#chẩn-đoán-popup) · [Kiểm thử](#kiểm-thử) · [Docker Compose](#docker-compose) · [Windows](#windows)

---

## Northflank

Phương án vận hành chính sử dụng hai dịch vụ nền `autotik-lite` và `autotik-lite-2`. Sau khi các dịch vụ khởi động thành công, bạn có thể tắt máy cá nhân mà không cần chạy thêm Azure hay Windows.

### Thiết lập dịch vụ

- Dùng [Dockerfile](./Dockerfile) ở thư mục gốc. Bản dựng tự cài Chromium và chạy kiểm thử mô phỏng. Lệnh khởi động mặc định là `python main.py`. Ứng dụng không mở cổng HTTP.
- Với gói **0.2 vCPU / 512 MB RAM**, bắt đầu với `1` instance cho mỗi dịch vụ và `max_pages = 1`. Theo dõi mức RAM thực tế khi Chromium mở trang.
- Để giữ lịch cục bộ, thống kê và ID tin nhắn Telegram qua các lần triển khai, gắn vùng lưu trữ riêng cho từng dịch vụ tại `/app/data` (cho phép UID `10001` ghi dữ liệu). Volume của Docker Compose không tự áp dụng trên Northflank.
- Sau khi thay đổi biến môi trường, triển khai lại dịch vụ tương ứng và kiểm tra dòng `Website` trong log. Nếu sửa cấu hình đóng gói trong image, cần build lại.

### Chia tác vụ theo tên miền

Bảng dưới đây minh họa cách chia đều 6 tác vụ (khi bật đủ 3 mục trong `services`). Tên dịch vụ không tự quyết định website — cần khai báo rõ qua `AUTOTIK_SITE`.

| Dịch vụ | `AUTOTIK_SITE` | `SERVICE_NAME` (tùy chọn) | Log khởi động dự kiến |
| --- | --- | --- | --- |
| `autotik-lite` | `tikfollowers.com` | `autotik-lite` | `Website: tikfollowers.com · 3 tác vụ` |
| `autotik-lite-2` | `tikfames.com` | `autotik-lite-2` | `Website: tikfames.com · 3 tác vụ` |

> **Lưu ý:** Nếu **không đặt** `AUTOTIK_SITE`, tiến trình dùng toàn bộ danh sách `sites` trong [config.json](./config.json) (mỗi dịch vụ chạy cả 6 tác vụ). Chia theo tên miền giúp tránh chạy trùng, nhưng khi một dịch vụ dừng thì dịch vụ còn lại sẽ không tự chạy thay.

### Kiểm tra nhanh sau mỗi lần triển khai

1. Trong **Deployments** của từng dịch vụ, đối chiếu commit với nhánh `main` và xác nhận trạng thái `Running 1/1`.
2. Trong **Logs**, chọn bản triển khai mới nhất và kiểm tra dòng `Website` để chắc chắn tiến trình nhận đúng tên miền và số tác vụ.
3. Đối chiếu hai dòng `Website` và loại lịch giữa hai dịch vụ. Nếu cả hai cùng nhận một website và đều dùng `Lịch cục bộ`, tác vụ có thể chạy trùng.
4. Trong **Metrics** và **Events**, theo dõi RAM, CPU và số lần khởi động lại. Nếu xuất hiện `OOMKilled`, kiểm tra mức RAM ngay trước thời điểm đó.

---

## Theo dõi qua Telegram

Ứng dụng tích hợp sẵn bảng điều khiển realtime qua Telegram (dùng thư viện chuẩn, không cần cài thêm package). Mỗi dịch vụ giữ **duy nhất 1 tin nhắn cố định** và tự cập nhật tại chỗ tiến độ của tất cả tác vụ, tránh spam khung chat.

### Biến môi trường

Thêm các biến sau vào mục **Environment** của từng dịch vụ trên Northflank (hoặc môi trường chạy cục bộ):

| Biến môi trường | Bắt buộc | Mô tả |
| --- | --- | --- |
| `TG_BOT_TOKEN` | Có | Token bot do `@BotFather` cấp. |
| `TG_CHAT_ID` | Có | ID tài khoản cá nhân (tra qua `@userinfobot`) hoặc ID nhóm (số âm). |
| `SERVICE_NAME` | Không | Tên hiển thị ở tiêu đề bảng điều khiển (mặc định lấy theo `AUTOTIK_SITE`). |

> **Bắt buộc:** Mở khung chat với bot vừa tạo và nhấn **Start** trước khi chạy tool, nếu không Telegram sẽ chặn bot gửi tin nhắn đầu tiên.

### Cơ chế hoạt động

- **Tự điều chỉnh nhịp cập nhật:** làm mới mỗi **5 giây** khi có tác vụ đang chạy (cập nhật thanh tiến độ `%`, bước hiện tại, số `OK` và `Lỗi`), và giãn ra **30 giây** khi tất cả tác vụ đang đếm ngược chờ lượt.
- **Giữ gọn khung chat:** tin nhắn bảng điều khiển gửi ở chế độ im lặng (`disable_notification`), lưu `message_id` vào `data/tg_dashboard.json` để tái sử dụng qua các lần khởi động lại. Nếu tin nhắn bị xóa thủ công, tool sẽ tự tạo bảng mới.
- **Cảnh báo sự cố:** khi tiến trình gặp lỗi nghiêm trọng buộc phải dừng, bot gửi thêm một tin nhắn báo động `❌` riêng có chuông.
- **Tự xử lý giới hạn API:** tự động tạm nghỉ theo `retry_after` khi gặp HTTP `429` để không làm gián đoạn Playwright.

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

Redis chỉ quản lý khóa và thời gian chờ; hồ sơ trình duyệt, số lần xác nhận và trạng thái tạm dừng vẫn thuộc từng tiến trình. Xem thêm tại [coordinator.py](./coordinator.py).

---

## Đọc log

| Dấu hiệu | Cách hiểu và kiểm tra |
| --- | --- |
| `Running 1/1`, CI/CD thành công | Tiến trình đã khởi động hoặc bản dựng đã đạt. Xem log từng tác vụ để biết kết quả thực tế. |
| `Đang quét video 97%` / `Chờ phản hồi` | Trang vẫn đang xử lý. Kể cả `100%` cũng chưa đủ để xác nhận thành công. |
| `Xác nhận 0` | Chưa ghi nhận lượt thành công nào trong dữ liệu hiện có của tác vụ và mục tiêu này. |
| `Xác nhận` tăng | Website báo thêm một lượt thành công (không đo trực tiếp biến động trên TikTok). |
| `Chờ lượt tiếp theo` | Đã lưu mốc đến hạn và nhường trang. Xem trường `next` trong `data/status.json` khi không có log mới. |
| `Xác minh / Popup, nhường lượt · 120s` | Chỉ tác vụ gặp popup bị hẹn lại; tác vụ khác vẫn chạy bình thường nếu đến hạn. |
| `Lỗi chọn` hoặc `Lỗi tải` lặp lại | Kiểm tra tệp gần nhất (ví dụ `data/tikfames.com-likes.json`) để xem tối đa 100 sự kiện. |
| `[TG] Lỗi HTTP` / `[TG] Không gửi được` | Lỗi kết nối tới Telegram API (kiểm tra lại `TG_BOT_TOKEN`, `TG_CHAT_ID` hoặc mạng). Không ảnh hưởng luồng chạy chính. |

### Quy tắc thời gian chờ

- Đồng hồ website (từ 1 giây đến 24 giờ) được cộng thêm 2 giây dự phòng; mốc đã lưu vẫn giữ hiệu lực ngay cả khi đồng hồ biến mất.
- Nếu trang không có trạng thái nhận diện được quá 20 giây (`Trang đứng yên không rõ trạng thái`), ứng dụng tải lại ngay mà không đợi đủ 10 lỗi liên tiếp. Dòng `Đã tải lại trang · Tổng` ghi nhận số lần tải lại.
- Giới hạn mỗi lượt là **720 giây** tổng thời gian, hoặc **120 giây** không đổi trạng thái. Ở chế độ nền, bước chọn tài khoản có giới hạn cộng dồn **120 giây** qua các lần tải lại.
- Khi gặp popup ở chế độ nền, tác vụ nhường lượt ngay và giữ lịch có sẵn từ website (hoặc hẹn lại sau **120 giây** nếu chưa có lịch).
- Trạng thái tạm dừng được lưu qua các lần khởi động lại nếu giữ nguyên thư mục `data/`. Dùng `--show` với cùng thư mục để tiếp tục thủ công.

---

## Chẩn đoán popup

Tìm `[POPUP]` trong **Logs**. Dòng `Có hộp thoại` cho biết có hộp thoại xuất hiện trên trang; dòng `Không thấy hộp thoại · Cụm chữ trên trang = security check` chỉ báo có cụm chữ trùng khớp, chưa đủ để kết luận IP bị chặn.

Trong **Shell** của dịch vụ Northflank, đọc bản ghi gần nhất của từng tác vụ bằng lệnh:

```sh
cat /app/data/popups/*.json
```

Kiểm tra các trường `time`, `task`, `reason` và `excerpt`. Ví dụ, cụm `Unlock more content` kèm `View a short ad` cho thấy trang yêu cầu xem quảng cáo để tiếp tục. Mỗi cặp website và tác vụ chỉ lưu bản mới nhất; đoạn trích tối đa 180 ký tự và tự ẩn khi gặp biểu mẫu hoặc nội dung nhạy cảm. Ứng dụng không chụp màn hình.

---

## Kiểm thử

Từ thư mục gốc, sau khi cài các gói trong [requirements.txt](./requirements.txt) và Chromium của Playwright:

```sh
python main.py --test
python -m unittest discover -s tests -v
```

- Lệnh đầu chạy trên trang mô phỏng với thư mục tạm, không gửi yêu cầu thật tới website và không gửi tin nhắn Telegram.
- Lệnh thứ hai chạy [bộ kiểm thử](./tests). Bài tích hợp Redis cần biến `TEST_REDIS_URL` trỏ tới cơ sở dữ liệu thử nghiệm riêng.

**Mốc kiểm thử [6973a37](https://github.com/nhtrung711/AutoTik-Lite/commit/6973a37df531868a2e6bc6736776fd8e773bf5f4)** đã đạt 6 trang mô phỏng và 15 bài kiểm thử (gồm cả Redis). Kết quả này chưa xác nhận mức RAM thực tế trên Northflank hay khả năng hoàn tất tác vụ trên website thật.

---

## Docker Compose

Dùng [compose.yaml](./compose.yaml) khi chạy trên máy cá nhân hoặc VPS. Kiểm tra các phiên đang chạy trước khi khởi động thêm bản mới:

```sh
docker compose up -d --build
docker compose ps
docker compose logs -f --tail=100
```

Nhấn `Ctrl+C` để thoát màn hình log (container vẫn chạy nền). Để kiểm tra popup gần đây:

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

Chỉ sử dụng với tài khoản và nội dung bạn được phép quản lý, tuân thủ điều khoản của các nền tảng. Giữ bí mật thư mục `data/`, `TG_BOT_TOKEN`, khóa SSH và chuỗi kết nối Redis.

**nhtzxje** · [@nhtrung711](https://github.com/nhtrung711)
