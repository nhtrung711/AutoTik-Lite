# AutoTik-Lite trên Northflank

Dùng Dockerfile ở thư mục gốc cho cả hai background worker. Chọn một replica mỗi service. Giữ entrypoint và CMD của image. Không mở cổng HTTP. Dùng volume riêng cho mỗi service tại /app/data, UID 10001 cần có quyền ghi.

| Service | AUTOTIK_SITE | Lệnh mặc định |
|---|---|---|
| autotik-lite | tikfollowers.com | python tik.py |
| autotik-lite-2 | tikfames.com | python tik.py |

Nếu đang dùng lệnh tùy chỉnh, bỏ lệnh đó để dùng CMD mới. Liveness probe vẫn là `python heartbeat.py`. Biến AUTOTIK_SITE phải trùng một tên miền đã bật trong config.json. Tên service không tự chọn website.

## Hành vi của bản chạy nền

- Đọc username, video và services từ config.json. Kiểm tra đích trước khi triển khai. Dùng URL video đầy đủ. Mặc định chạy follow, likes và views song song trên từng website.
- Có thể đặt AUTOTIK_KINDS theo từng service để thay danh sách tác vụ. Các tên hợp lệ gồm followers, likes, views, shares, favorites và comments, cách nhau bằng dấu phẩy.
- Ghi lịch vào data/tik-due.json. Có thể dùng AUTOTIK_REDIS_URL để chia sẻ lịch với tiến trình cũ. Không chạy song song bản cũ và mới cho cùng website. Lịch cục bộ của bản cũ không được nhập tự động.
- Khi website yêu cầu xác minh, tác vụ ghi log và dừng đến khi khởi động lại. Không có trình giải CAPTCHA hoặc chuyển phiên từ Edge. Heartbeat chỉ kiểm tra tiến trình, không chứng minh website chấp nhận yêu cầu.
- Thống kê dùng TikWM như tệp gốc. Tên người dùng hoặc link video được gửi cho TikWM để lấy số liệu. Nếu không lấy được số liệu, chương trình thử dùng thống kê tìm kiếm của website. Mức tăng quan sát được có thể bao gồm các tương tác từ nguồn khác. Bản chạy nền ghi log thay cho bảng terminal. Discord và Telegram thuộc main.py. Bộ lọc tài nguyên và AUTOTIK_WEB_MODE thuộc chế độ trình duyệt. Tệp tik.py cần các mô-đun đi kèm của dự án.
- Nếu đã cấu hình AUTOTIK_PROXY_URL, phiên HTTP sử dụng proxy này và không tự chuyển qua kết nối trực tiếp khi lỗi. Không áp dụng danh sách AUTOTIK_PROXY_BYPASS của trình duyệt.

## Chạy thủ công trong terminal

Dùng thư mục dự án có các mô-đun đi kèm và cài thư viện trong requirements.txt. Chạy `python tik.py --interactive` để mở menu chọn tính năng, website, tài khoản, video và số vòng. Không chạy trùng với dịch vụ trực tuyến trên cùng đích.

- Chế độ CLI nhận một hoặc nhiều username, link video đầy đủ hoặc link rút gọn HTTPS của TikTok. Chọn `--site tikfollowers`, `--site tikfames` hoặc `--site both`.
- `--kind` nhận tên, số thứ tự 1–6, các mục phân tách bằng dấu phẩy hoặc `all`. Có thể chọn tương tự trong AUTOTIK_KINDS. Các số lần lượt là followers, likes, views, shares, favorites và comments.
- `--list` đọc mỗi dòng một tài khoản từ AUTOTIK_LIST_PATH, mặc định /storage/emulated/0/ListAccID.txt. Dòng trống, phần sau dấu # và tên trùng được bỏ qua.
- `--once` thử một lượt. `--rounds N` dừng sau N lượt thành công mỗi tác vụ, với 0 là không giới hạn. Chế độ thủ công có bảng trạng thái, đồng hồ, nhật ký và tổng kết. Dùng Ctrl+C để dừng.
- Để đặt nhiều đích trên một service, dùng `python tik.py --server --list` với AUTOTIK_LIST_PATH trỏ đến tệp trên volume và thêm link video dưới dạng đối số nếu chạy tác vụ video. Trong chế độ server, chọn loại bằng AUTOTIK_KINDS và website bằng AUTOTIK_SITE.
- Khi dịch vụ hết tác vụ khả dụng, tiến trình nền giữ heartbeat để tránh vòng lặp khởi động lại. Kiểm tra log và khởi động lại sau khi xử lý nguyên nhân.

## Kiểm tra và quay lui

Kiểm tra từng image trước khi triển khai. Các lệnh sau không gửi yêu cầu ra website.

```sh
docker build -t autotikl:tik .
docker run --rm --network none -e AUTOTIK_SITE=tikfollowers.com autotikl:tik python tik.py --test
docker run --rm --network none -e AUTOTIK_SITE=tikfames.com autotikl:tik python tik.py --test
docker run --rm --network none autotikl:tik python test_tik.py
```

Sau khi triển khai, kiểm tra dòng tên miền và danh sách tác vụ trong log. Nếu cần quay lui, chọn image trước hoặc đặt CMD thành `python main.py`, giữ nguyên entrypoint và triển khai lại.
