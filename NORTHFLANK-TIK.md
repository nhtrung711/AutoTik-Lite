# AutoTik-Lite trên Northflank

Dùng Dockerfile ở thư mục gốc cho cả hai background worker. Chọn một replica mỗi service. Giữ entrypoint và CMD của image. Không mở cổng HTTP. Dùng volume riêng cho mỗi service tại /app/data, UID 10001 cần có quyền ghi.

| Service | AUTOTIK_SITE | Lệnh mặc định |
|---|---|---|
| autotik-lite | tikfollowers.com | python tik.py |
| autotik-lite-2 | tikfames.com | python tik.py |

Nếu đang dùng lệnh tùy chỉnh, bỏ lệnh đó để dùng CMD mới. Liveness probe vẫn là `python heartbeat.py`. Biến AUTOTIK_SITE phải trùng một tên miền đã bật trong config.json. Tên service không tự chọn website.

## Hành vi của bản chạy nền

- Đọc username, video và services từ config.json. Kiểm tra đích trước khi triển khai. Dùng URL video đầy đủ. Mặc định chạy follow, likes và views tuần tự trên từng website.
- Có thể đặt AUTOTIK_KINDS theo từng service để thay danh sách tác vụ. Các tên hợp lệ gồm followers, likes, views, shares, favorites và comments, cách nhau bằng dấu phẩy.
- Ghi lịch vào data/tik-due.json. Có thể dùng AUTOTIK_REDIS_URL để chia sẻ lịch với tiến trình cũ. Không chạy song song bản cũ và mới cho cùng website. Lịch cục bộ của bản cũ không được nhập tự động.
- Khi website yêu cầu xác minh, tác vụ ghi log và dừng đến khi khởi động lại. Không có trình giải CAPTCHA hoặc chuyển phiên từ Edge. Heartbeat chỉ kiểm tra tiến trình, không chứng minh website chấp nhận yêu cầu.
- Bản chạy nền không dùng menu tương tác, thống kê của bên thứ ba, bảng terminal, Discord hoặc Telegram. Bộ lọc tài nguyên và AUTOTIK_WEB_MODE thuộc chế độ trình duyệt. Tệp tik.py cần các mô-đun đi kèm của dự án.
- Nếu đã cấu hình AUTOTIK_PROXY_URL, phiên HTTP sử dụng proxy này và không tự chuyển qua kết nối trực tiếp khi lỗi. Không áp dụng danh sách AUTOTIK_PROXY_BYPASS của trình duyệt.

## Kiểm tra và quay lui

Kiểm tra từng image trước khi triển khai. Các lệnh sau không gửi yêu cầu ra website.

```sh
docker build -t autotikl:tik .
docker run --rm --network none -e AUTOTIK_SITE=tikfollowers.com autotikl:tik python tik.py --test
docker run --rm --network none -e AUTOTIK_SITE=tikfames.com autotikl:tik python tik.py --test
docker run --rm --network none autotikl:tik python test_tik.py
```

Sau khi triển khai, kiểm tra dòng tên miền và danh sách tác vụ trong log. Nếu cần quay lui, chọn image trước hoặc đặt CMD thành `python main.py`, giữ nguyên entrypoint và triển khai lại.
