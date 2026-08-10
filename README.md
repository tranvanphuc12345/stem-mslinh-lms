# STEM MSLINH LMS

Hệ thống quản lý học tập viết bằng Flask và SQLite, gồm đăng ký khóa học có xét duyệt, bài giảng video, theo dõi tiến độ, bài kiểm tra và dashboard dành cho giáo viên/quản trị viên.

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https%3A%2F%2Fgithub.com%2Ftranvanphuc12345%2Fstem-mslinh-lms)

## Chức năng chính

- Phân quyền học viên, giáo viên và quản trị viên.
- Học viên gửi mục tiêu và thời gian học dự kiến để chờ xét duyệt.
- Theo dõi tỷ lệ xem video; yêu cầu tối thiểu 75%.
- Làm bài thực hành và gửi giảng viên chấm.
- Chỉ mở bài kế tiếp sau khi hoàn thành video và bài tập.
- Dashboard theo dõi học viên, hồ sơ đăng ký, tiến độ và lịch sử truy cập.
- Các khóa STEM, Toán, Vật lý, Tiếng Anh và Computer Science.

## Chạy trên máy cá nhân

```powershell
python -m pip install -r requirements.txt
$env:LMS_SECRET_KEY = "mot-chuoi-ngau-nhien-dai"
$env:LMS_ADMIN_EMAIL = "admin@example.com"
$env:LMS_ADMIN_PASSWORD = "mat-khau-quan-tri-rieng"
python app.py
```

Mở `http://127.0.0.1:5000`.

Nếu không khai báo `LMS_ADMIN_PASSWORD`, ứng dụng tạo một mật khẩu ngẫu nhiên không được lưu trong mã nguồn. Vì vậy, hãy luôn khai báo biến này khi cần đăng nhập tài khoản quản trị.

## Triển khai

Xem [DEPLOYMENT.md](DEPLOYMENT.md) để triển khai bằng Render. Không commit `.env`, `lms.db`, mật khẩu, khóa bí mật hoặc dữ liệu thật của học viên.

SQLite trên gói Render miễn phí chỉ phù hợp với bản demo vì dữ liệu có thể bị tạo lại sau khi dịch vụ khởi động hoặc triển khai lại. Hệ thống dùng thật nên chuyển sang PostgreSQL.
