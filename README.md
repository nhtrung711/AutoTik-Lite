# AutoTik-Lite

**Sáu tác vụ, một trang trình duyệt tại một thời điểm.** AutoTik-Lite dùng Python và Playwright để chạy lần lượt các tác vụ theo dõi, thả tim và tăng lượt xem trên TikFollowers và TikFames. Khi một trang bắt đầu đếm ngược, chương trình lưu giờ hẹn rồi chuyển sang việc khác. Khi tất cả đều đang chờ, chương trình đóng trình duyệt để giải phóng bộ nhớ.

[Chạy trên Windows](#windows) · [Docker Compose](#docker-compose) · [Northflank](#northflank) · [Đọc nhật ký](#đọc-nhật-ký)

## Cấu hình

Mở [config.json](./config.json) và kiểm tra tài khoản, video trước khi chạy. Ví dụ dưới đây dùng dữ liệu minh họa.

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

| Trường | Cách đặt |
| --- | --- |
| `username` | Tên tài khoản cho `follow`, viết thường và bỏ dấu `@`. |
| `video` | Link đầy đủ cho `likes` và `views`. Bỏ dấu `?` và mọi tham số phía sau. |
| `max_pages` | Chọn `1` để chạy lần lượt hoặc `2` để chạy song song trên hai website khác nhau. |
| `browser` | Chọn `chromium` khi dùng Docker. Có thể chọn `msedge` trên máy đã cài Microsoft Edge. |
| `services` | Giữ ít nhất một mục trong `follow`, `likes`, `views`. |
| `sites` | Giữ một hoặc cả hai tên miền trong ví dụ. |

Chương trình kiểm tra cả `username` và `video` lúc khởi động, kể cả khi chỉ bật một dịch vụ. Sau khi sửa cấu hình, hãy khởi động lại chương trình.

## Windows

Cần Python 3.10 trở lên. Các tệp `.bat` nằm ở thư mục gốc của dự án. Không cần cài Violentmonkey.

1. Chạy [1-Cai-dat.bat](./1-Cai-dat.bat) để tạo môi trường Python, cài Playwright và Chromium, rồi chạy kiểm thử ngoại tuyến. Chờ dòng `PASS`.
2. Chạy [2-Chay.bat](./2-Chay.bat) để bắt đầu. Giữ cửa sổ nhật ký mở trong lúc chạy.
3. Nhấn `Ctrl+C` hoặc chạy [3-Dung.bat](./3-Dung.bat) để dừng. Đợi tiến trình thoát trước khi mở lại.

Muốn xem trực tiếp các bước trên trang, hãy dừng phiên hiện tại rồi chạy [Xem-trinh-duyet.bat](./Xem-trinh-duyet.bat). Chế độ này vẫn thực hiện tác vụ thật.

### Kiểm thử ngoại tuyến

Sau khi cài đặt, có thể chạy lại phép thử từ PowerShell trong thư mục dự án.

```powershell
.\.venv\Scripts\python.exe main.py --test
```

Phép thử dùng trang mô phỏng và thư mục tạm để kiểm tra giới hạn số trang, lịch chờ và việc đọc lại trạng thái. Kết quả `PASS` chỉ xác nhận các bước mô phỏng. Phép thử không gửi yêu cầu đến hai website.

## Lịch chờ và tạm dừng

- Chạy nền gặp `Xác minh / Popup` sẽ nhường lượt ngay cho tác vụ đã đến hạn. Tác vụ bị chặn được hẹn lại sau 120 giây nếu chưa có lịch chờ từ website. Chế độ `--show` vẫn cho xử lý thủ công.

- Chương trình lưu đồng hồ từ 1 giây đến 24 giờ và cộng 2 giây dự phòng. Khi đồng hồ biến mất, mốc đã thấy vẫn được giữ. Đồng hồ chờ không được tính là xác nhận thành công.
- Một lượt có giới hạn 720 giây hoặc 120 giây không đổi trạng thái. Riêng bước chọn tài khoản khi chạy nền có giới hạn cộng dồn 120 giây qua các lần tải lại. Nếu không tìm được một lựa chọn rõ ràng, ứng dụng nhường lượt rồi hẹn thử lại sau 120 giây. Các thao tác đọc và đóng trang có thể cần thêm thời gian.
- Chế độ nền giữ trạng thái tạm dừng qua lần khởi động lại. Dùng `--show` với cùng thư mục dữ liệu để tiếp tục trên giao diện. Nếu mọi tác vụ đã tạm dừng, tiến trình nền sẽ chờ và vẫn nhận lệnh dừng.
- Để chạy kiểm thử ngoại tuyến sau khi cài Chromium, dùng `python -m unittest discover -s tests -v`. Bài kiểm thử tích hợp Redis chỉ chạy khi có `TEST_REDIS_URL` trỏ tới cơ sở dữ liệu thử nghiệm riêng.

## Lịch chung tùy chọn

Mặc định mỗi máy có lịch riêng. `AUTOTIK_SITE` giới hạn một tên miền. Để chống chạy trùng khi nhiều máy có cùng tác vụ, cần cấu hình cùng một Redis trên **tất cả** các máy liên quan. Không có dịch vụ Redis nào được tự động tạo.

1. Dừng các phiên xử lý trùng và đợi hết các lịch chờ cũ. Chương trình không nhập lịch cục bộ cũ vào Redis.
2. Dùng biến môi trường bí mật `AUTOTIK_REDIS_URL` trỏ tới cùng cơ sở dữ liệu hỗ trợ Lua. Dùng kết nối TLS `rediss://` giữa các máy, bật lưu bền vững và tránh chính sách xóa khóa khi thiếu bộ nhớ. Không lưu URL chứa mật khẩu trong Git. Compose chuyển biến từ môi trường chạy vào container.
3. Tạo lại container sau khi thay đổi biến và kiểm tra dòng `Lịch chung Redis` trên từng máy. Dòng `Lịch cục bộ` cho biết máy đó vẫn có thể chạy trùng. Khi đã khai báo Redis nhưng kết nối lỗi, chương trình dừng thay vì tự chuyển sang lịch riêng.

Khóa theo website, dịch vụ và mã băm mục tiêu. Phiên khác chờ khi đã có chủ hoặc còn thời gian chờ. Khóa ban đầu hết hạn sau 17 phút nếu tiến trình chết, có thể lâu hơn nếu đã ghi nhận đồng hồ dài. Sau khi hoàn tất, lịch dùng thời gian chờ còn lại, tối thiểu 15 giây. Mất dữ liệu Redis hoặc tiến trình bị treo quá thời hạn khóa có thể làm mất bảo đảm loại trừ. Lịch chung không đồng bộ hồ sơ trình duyệt, số liệu thống kê hay nút tạm dừng trên từng máy.

## Docker Compose

Từ thư mục chứa [compose.yaml](./compose.yaml), chạy hai lệnh sau để khởi động và xem nhật ký.

```sh
docker compose up -d --build
docker compose logs -f
```

Nhấn `Ctrl+C` để thoát màn hình nhật ký. Container vẫn chạy. Để dừng dịch vụ và giữ dữ liệu, dùng `docker compose down`.

Compose gắn `config.json` ở chế độ chỉ đọc và lưu thư mục `/app/data` trong volume `state`. Sau khi sửa cấu hình, chạy `docker compose restart`.

## Northflank

Dùng [Dockerfile](./Dockerfile) ở thư mục gốc để triển khai một tiến trình chạy nền. Dockerfile cài Chromium, chạy kiểm thử khi build và khởi động bằng `python main.py`.

- **Tài nguyên** · Với 0,2 vCPU và 512 MB RAM, nên bắt đầu với một instance và `max_pages` bằng `1`. Theo dõi CPU và RAM trong **Metrics**.
- **Mạng** · Ứng dụng không có máy chủ HTTP nên có thể để trống phần **Ports**.
- **Dữ liệu** · Nếu cần giữ lịch và thống kê qua các lần triển khai, gắn vùng lưu trữ bền vững tại `/app/data` và cấp quyền ghi cho UID `10001`. Volume trong Compose chỉ áp dụng khi chạy bằng Compose.
- **Kiểm tra** · Trong **Logs**, chọn đúng bản triển khai mới nhất. Tìm dòng `AutoTik Lite · tối đa 1 trang`, sau đó kiểm tra tên miền và tác vụ ở các dòng tiếp theo.

Khi dịch vụ chạy trên Northflank, có thể tắt máy cá nhân. Tránh chạy thêm bản Windows cho cùng mục tiêu vì hai máy có lịch chờ riêng.

## Đọc nhật ký

```text
18:30:45 tikfollowers.com/follow Đang gửi follower 59% · Xác nhận 0
18:31:00 tikfollowers.com/follow Chờ lượt tiếp theo 03:45 · Xác nhận 0
18:31:05 tikfollowers.com/follow Chờ lượt tiếp theo · 223s
18:31:06 tikfames.com/follow · Mở trang
```

Trong ví dụ này, TikFollowers báo còn thời gian chờ. Chương trình hẹn kiểm tra lại sau 223 giây rồi mở TikFames. Nếu trang đang bận, tác vụ đến hạn sẽ đợi đến khi có chỗ trống.

| Dấu hiệu | Ý nghĩa |
| --- | --- |
| `Đang gửi … 59%` | Tiến trình hiển thị trên trang. Ngay cả mức 100% vẫn có thể đang chờ kết quả. |
| `Chờ lượt tiếp theo` | Website đang đếm ngược. Trạng thái này cũng xuất hiện khi lượt trước vẫn còn hiệu lực. |
| `Xác nhận 0` | Script chưa ghi nhận lượt thành công nào cho mục tiêu và dịch vụ trên website đó trong dữ liệu hiện có. |
| `Xác nhận` tăng từ 2 lên 3 | Script ghi nhận thêm một lần website báo thành công. Số này đếm lượt xác nhận, không đo lượng tương tác thực tế trên TikTok. |

## Dữ liệu và xử lý sự cố

- **Không có log mới** · Mở `data/status.json` và xem trường `next` của từng tác vụ. Khi mọi tác vụ đều đang chờ, chương trình có thể im lặng đến lần chạy kế tiếp.
- **Cần xem lại một lượt** · Tệp như `data/tikfames.com-likes.json` lưu trạng thái gần nhất và tối đa 100 sự kiện khi chương trình đọc được dữ liệu cuối lượt.
- **Báo đã có bản khác chạy** · Kiểm tra tiến trình đang dùng cùng thư mục `data/`. Dừng phiên cũ trước khi mở phiên mới.
- **Trang đóng hoặc quá thời gian xử lý** · Chương trình hẹn thử lại sau 120 giây. Nếu tình trạng lặp lại, kiểm tra bộ nhớ và dùng chế độ hiện trình duyệt trên Windows để xem trang đang yêu cầu gì.

> [!NOTE]
> Chỉ sử dụng với tài khoản và nội dung bạn được phép quản lý. Kiểm tra điều khoản của các nền tảng trước khi chạy. Giữ riêng thư mục `data/` vì thư mục này chứa hồ sơ trình duyệt và lịch sử hoạt động.

---

**nhtzxje** · [@nhtrung711](https://github.com/nhtrung711)

## Chẩn đoán popup trên Docker Compose

Khi gặp `Xác minh / Popup`, dòng `[POPUP]` cho biết chương trình có thấy hộp thoại hay chỉ phát hiện cụm chữ trên trang. Ví dụ, `Không thấy hộp thoại · Cụm chữ trên trang = security check` chưa đủ để kết luận trang chặn IP. Cách nhường lượt và thời gian chờ vẫn giữ nguyên.

```bash
sudo docker compose logs --since=30m | grep -F '[POPUP]'
sudo docker compose exec -T autotikl sh -c 'cat /app/data/popups/*.json'
```

Lệnh thứ hai đọc bản ghi mới nhất của từng cặp website và tác vụ. Kiểm tra trường `time` vì bản ghi có thể từ lần chạy trước. Tệp chỉ xuất hiện sau khi phát hiện popup và ghi thành công. Trường `excerpt` chứa tối đa 180 ký tự từ hộp thoại và có thể trống khi có biểu mẫu, từ khóa nhạy cảm hoặc không thấy hộp thoại. Ứng dụng không chụp ảnh màn hình. Kiểm tra và che thông tin cá nhân trước khi chia sẻ tệp.
