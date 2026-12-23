# AutoTik-Lite

AutoTik-Lite dùng Python và Playwright để quản lý ba tác vụ `follow`, `likes` và `views` trên TikFollowers và TikFames. Mỗi cặp website và tác vụ có lịch riêng. Với `max_pages = 1`, mỗi tiến trình chỉ mở một trang tại một thời điểm. Khi tất cả tác vụ đều phải chờ, chương trình đóng trình duyệt để tiết kiệm RAM.

[Northflank](#northflank) · [Cấu hình](#cấu-hình) · [Đọc log](#đọc-log) · [Chẩn đoán popup](#chẩn-đoán-popup) · [Kiểm thử](#kiểm-thử) · [Docker Compose](#docker-compose) · [Windows](#windows)

## Northflank

Phương án chính dùng hai dịch vụ nền `autotik-lite` và `autotik-lite-2`. Có thể tắt máy cá nhân sau khi các dịch vụ khởi động. Không cần chạy thêm Azure hoặc Windows.

### Kiểm tra nhanh sau mỗi lần triển khai

1. Trong **Deployments** của từng dịch vụ, đối chiếu commit với nhánh `main` và kiểm tra trạng thái `Running 1/1`.
2. Trong **Logs**, chọn bản triển khai mới nhất. Tìm dòng `Website` để biết tiến trình thực sự nhận tên miền nào và bao nhiêu tác vụ.
3. So sánh hai dòng `Website` và loại lịch trên hai dịch vụ. Nếu cả hai cùng nhận một website và dùng `Lịch cục bộ`, tác vụ có thể chạy trùng.
4. Trong **Metrics** và **Events**, kiểm tra RAM, CPU và số lần khởi động lại. Nếu có `OOMKilled`, kiểm tra mức dùng RAM ngay trước thời điểm đó.

**Ví dụ chia đều sáu tác vụ** khi bật đủ ba mục trong `services`. Đây là cấu hình đề xuất để đối chiếu với log. Tên dịch vụ không tự quyết định website.

| Dịch vụ | Biến môi trường lúc chạy `AUTOTIK_SITE` | Log khởi động dự kiến |
| --- | --- | --- |
| `autotik-lite` | `tikfollowers.com` | `Website: tikfollowers.com · 3 tác vụ` |
| `autotik-lite-2` | `tikfames.com` | `Website: tikfames.com · 3 tác vụ` |

Nếu **không đặt** `AUTOTIK_SITE`, tiến trình dùng toàn bộ danh sách `sites` trong [config.json](./config.json). Với cấu hình mẫu, mỗi dịch vụ sẽ nhận cả sáu tác vụ. Chia theo tên miền giúp tránh trùng nhưng khi một dịch vụ dừng, dịch vụ còn lại sẽ không tự nhận phần việc của nó.

### Thiết lập dịch vụ

- Dùng [Dockerfile](./Dockerfile) ở thư mục gốc. Bản dựng cài Chromium và chạy kiểm thử mô phỏng. Lệnh khởi động mặc định là `python main.py`. Ứng dụng không mở cổng HTTP.
- Với gói 0,2 vCPU và 512 MB RAM, bắt đầu với một instance mỗi dịch vụ và `max_pages` bằng `1`. Theo dõi mức sử dụng thực tế khi Chromium mở trang.
- Để giữ lịch cục bộ và thống kê qua các lần triển khai, gắn vùng lưu trữ riêng cho từng dịch vụ tại `/app/data`, cho phép UID `10001` ghi dữ liệu. Volume Docker Compose không tự xuất hiện trên Northflank.
- Sau khi thay đổi biến môi trường, triển khai lại dịch vụ tương ứng và kiểm tra dòng `Website`. Nếu sửa cấu hình đóng gói trong image, cần build lại.

## Cấu hình

Mẫu dưới đây minh họa cách điền [config.json](./config.json).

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

- `username` dùng cho `follow`. Viết thường và bỏ dấu `@`. `video` dùng cho `likes` và `views`. Dùng liên kết đầy đủ, bỏ phần từ dấu `?` trở đi. Chương trình kiểm tra cả hai trường ngay cả khi chỉ bật một tác vụ.
- `sites` và `services` phải có ít nhất một phần tử. Nếu đặt `AUTOTIK_SITE`, giá trị phải thuộc `sites`.
- `max_pages` nhận `1` hoặc `2`. Hai trang chỉ chạy song song trên hai website khác nhau. Dùng `chromium` trong Docker hoặc `msedge` trên máy đã cài Edge.

### Khi nhiều tiến trình cùng nhận một tác vụ

Mặc định, mỗi tiến trình dùng lịch riêng. Để phối hợp cùng một mục tiêu, website và tác vụ, các tiến trình liên quan cần cùng dùng một cơ sở dữ liệu Redis hỗ trợ Lua.

1. Dừng các phiên trùng và đợi hết thời gian chờ cũ. Lịch cục bộ không tự chuyển sang Redis.
2. Đặt `AUTOTIK_REDIS_URL` dưới dạng biến bí mật. Ưu tiên TLS với `rediss://`, bật lưu bền vững và tránh tự xóa khóa khi thiếu bộ nhớ. Dự án không tự tạo Redis.
3. Khởi động lại với cấu hình mới và kiểm tra dòng `Lịch chung Redis` trên từng dịch vụ. Nếu đã cấu hình Redis mà kết nối thất bại, ứng dụng sẽ dừng.

Redis chỉ phối hợp khóa và thời gian chờ. Hồ sơ trình duyệt, số lần xác nhận và trạng thái tạm dừng vẫn thuộc từng tiến trình. Nếu Redis mất dữ liệu hoặc khóa hết hạn khi một phiên còn treo, tác vụ vẫn có thể chạy trùng. Xem [coordinator.py](./coordinator.py) để biết cách quản lý khóa.

## Đọc log

| Dấu hiệu | Cách hiểu và kiểm tra |
| --- | --- |
| `Running 1/1`, CI/CD thành công | Tiến trình đã khởi động hoặc bản dựng đã đạt. Xem log từng tác vụ để biết kết quả thực tế. |
| `Đang quét video 97%` hoặc `Chờ phản hồi` | Trang vẫn đang xử lý. Kể cả 100% cũng chưa đủ để xác nhận thành công. |
| `Xác nhận 0` | Chưa ghi nhận lượt thành công nào trong dữ liệu hiện có của tác vụ và mục tiêu này. |
| `Xác nhận` tăng | Website báo thêm một lần thành công. Con số này không đo trực tiếp mức thay đổi trên TikTok. |
| `Chờ lượt tiếp theo` | Chương trình lưu thời điểm đến hạn rồi nhường trang. Khi không có log mới, xem trường `next` trong `data/status.json`. |
| `Xác minh / Popup, nhường lượt · 120s` | Chỉ tác vụ gặp popup được hẹn lại. Tác vụ khác có thể chạy ngay nếu đã đến hạn. |
| `Lỗi chọn` hoặc `Lỗi tải` lặp lại | Xem tên tác vụ và thời điểm chuyển bước. Kiểm tra tệp gần nhất, ví dụ `data/tikfames.com-likes.json`, để xem tối đa 100 sự kiện. |

### Thời gian chờ

- Đồng hồ website từ 1 giây đến 24 giờ được cộng thêm 2 giây dự phòng. Mốc đã lưu vẫn có hiệu lực khi đồng hồ biến mất.
- Nếu trang không có trạng thái nhận diện được trong hơn 20 giây, ứng dụng yêu cầu tải lại ngay khi phát hiện `Trang đứng yên không rõ trạng thái`. Không cần đợi 10 lỗi liên tiếp. Dòng `Đã tải lại trang · Tổng` cho biết bộ đếm tải lại đã tăng. Các lỗi khác vẫn dùng quy tắc riêng.
- Giới hạn mỗi lượt là 720 giây, hoặc 120 giây không đổi trạng thái. Khi chạy nền, bước chọn tài khoản có giới hạn cộng dồn 120 giây qua các lần tải lại. Việc đọc và đóng trang có thể mất thêm thời gian.
- Khi gặp popup, chế độ nền nhường lượt ngay và giữ lịch có sẵn từ website. Nếu chưa có lịch, tác vụ được hẹn lại sau 120 giây.
- Trạng thái tạm dừng được lưu qua lần khởi động lại nếu còn thư mục dữ liệu. Dùng `--show` với cùng thư mục để tiếp tục thủ công.

## Chẩn đoán popup

Tìm `[POPUP]` trong **Logs**. Dòng `Có hộp thoại` cho biết chương trình thấy một hộp thoại trên trang. Dòng `Không thấy hộp thoại · Cụm chữ trên trang = security check` chỉ cho biết có cụm chữ trùng khớp. Chưa thể kết luận IP bị chặn từ dấu hiệu này.

Trong **Shell** của dịch vụ Northflank, đọc bản ghi gần nhất của từng tác vụ bằng lệnh sau.

```sh
cat /app/data/popups/*.json
```

Kiểm tra `time`, `task`, `reason` và `excerpt`. Ví dụ, cụm `Unlock more content` kèm `View a short ad` cho thấy trang đang yêu cầu xem quảng cáo để tiếp tục. Ứng dụng chỉ ghi nhận và nhường lượt khi chạy nền.

Tệp được tạo sau khi phát hiện popup và ghi thành công. Mỗi cặp website và tác vụ chỉ giữ bản mới nhất. Đoạn trích dài tối đa 180 ký tự và có thể trống khi gặp biểu mẫu hoặc nội dung nhạy cảm. Ứng dụng không chụp màn hình. Hãy che thông tin cá nhân trước khi chia sẻ log hoặc tệp.

## Kiểm thử

Từ thư mục gốc, sau khi cài các gói trong [requirements.txt](./requirements.txt) và Chromium của Playwright, chạy hai lệnh sau trong môi trường Python của dự án.

```sh
python main.py --test
python -m unittest discover -s tests -v
```

Lệnh đầu dùng trang mô phỏng và thư mục tạm, không gửi yêu cầu thật tới hai website. Lệnh thứ hai chạy [bộ kiểm thử](./tests). Bài tích hợp Redis cần `TEST_REDIS_URL` trỏ tới cơ sở dữ liệu thử nghiệm riêng.

**Mốc kiểm thử [6973a37](https://github.com/nhtrung711/AutoTik-Lite/commit/6973a37df531868a2e6bc6736776fd8e773bf5f4)** đã đạt 6 trang mô phỏng và 15 bài kiểm thử, gồm cả Redis. Kết quả này chưa xác nhận mức RAM khi chạy trên Northflank hay khả năng hoàn tất tác vụ trên website thật.

## Docker Compose

Dùng [compose.yaml](./compose.yaml) nếu muốn chạy riêng trên máy cá nhân hoặc VPS. Kiểm tra các phiên đang chạy trước khi khởi động thêm một bản.

```sh
docker compose up -d --build
docker compose ps
docker compose logs -f --tail=100
```

Nhấn `Ctrl+C` để thoát màn hình log. Container vẫn chạy. Để xem popup gần đây, dùng các lệnh sau.

```sh
docker compose logs --since=30m | grep -F '[POPUP]'
docker compose exec -T autotikl sh -c 'cat /app/data/popups/*.json'
```

Compose gắn `config.json` ở chế độ chỉ đọc và lưu `/app/data` trong volume `state`. Dùng `docker compose restart` sau khi sửa cấu hình JSON, `docker compose stop` để tạm dừng và `docker compose start` để chạy lại. Tránh `docker compose down -v` nếu cần giữ dữ liệu.

Nếu ngừng dùng Azure, dừng container rồi chọn **Stop** trên Azure Portal. Kiểm tra trạng thái **Stopped (deallocated)**. Ổ đĩa và địa chỉ IP công cộng vẫn có thể phát sinh phí.

## Windows

Cài Python 3.10 trở lên. Các tệp sau nằm trong thư mục gốc.

1. Chạy [1-Cai-dat.bat](./1-Cai-dat.bat) để cài môi trường và chờ kiểm thử báo `PASS`.
2. Dùng [2-Chay.bat](./2-Chay.bat) để chạy. Giữ cửa sổ log mở.
3. Dùng [3-Dung.bat](./3-Dung.bat) hoặc `Ctrl+C` để dừng. Đợi tiến trình thoát trước khi mở phiên khác.

[Xem-trinh-duyet.bat](./Xem-trinh-duyet.bat) mở giao diện và **thực hiện tác vụ thật**. Để chỉ kiểm thử ngoại tuyến, chạy `.\.venv\Scripts\python.exe main.py --test` trong PowerShell.

---

Chỉ sử dụng với tài khoản và nội dung bạn được phép quản lý, tuân thủ điều khoản của các nền tảng. Giữ riêng thư mục `data/`, khóa SSH và thông tin kết nối Redis.

**nhtzxje** · [@nhtrung711](https://github.com/nhtrung711)
