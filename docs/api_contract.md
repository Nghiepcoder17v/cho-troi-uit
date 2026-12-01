# 📄 API Contract - Chợ Trời UIT (MVP)

Tài liệu này quy định các cổng giao tiếp giữa Frontend và Backend. **Swagger tự sinh** (luôn đúng với code): `http://localhost:8000/docs`.

## Quy ước chung

- Dữ liệu vào/ra là JSON. Thành công luôn có dạng `{"status": "success", "data": ..., "message"?: ...}`.
- API cần đăng nhập dùng JWT trong cookie `access_token` do backend đặt với các cờ `HttpOnly`, `Secure`, `SameSite=Lax`. Frontend gửi cookie bằng `credentials: "include"`; token không xuất hiện trong JSON hoặc JavaScript storage. Danh tính (`seller_id`, `buyer_id`) **luôn lấy từ token**, không nhận từ client.
- Lỗi theo chuẩn FastAPI: `{"detail": "<thông báo>"}` (lỗi validate `422` có `detail` là danh sách chi tiết từng trường).
- Thời gian là **UTC**, định dạng ISO-8601. Tiền (VND) trả về dạng **số**, không phải chuỗi.

| Mã | Ý nghĩa |
|----|---------|
| 400 | Vi phạm quy tắc nghiệp vụ (tự mua hàng của mình, giá đề nghị > giá niêm yết...) |
| 401 | Thiếu / sai / hết hạn token, hoặc sai email/mật khẩu |
| 403 | Không đủ quyền; `EMAIL_NOT_VERIFIED` khi tài khoản chưa xác minh |
| 404 | Không tìm thấy (sản phẩm, danh mục, người dùng, review). Sản phẩm `Hidden` cũng trả 404 |
| 409 | Xung đột (email/MSSV đã đăng ký; sản phẩm đã bán) |
| 429 | Rate limit theo IP và/hoặc tài khoản; có `Retry-After` |
| 422 | Dữ liệu gửi lên không hợp lệ |

---

## 1. Xác thực (Authentication)

### Đăng ký — `POST /api/auth/register`
Chỉ nhận email `@gm.uit.edu.vn`; MSSV (8 chữ số) phải trùng phần trước `@`; mật khẩu 8–72 byte.
Email được chuẩn hóa chữ thường trước khi lưu. Tài khoản mới luôn bắt đầu
`email_verified: false`; backend gửi liên kết xác minh có thời hạn, dùng một lần.
Response không chứa verification token. Không thể dùng marketplace trước khi xác minh.
```json
{
  "email": "25520001@gm.uit.edu.vn",
  "student_id": "25520001",
  "full_name": "Hà Văn Nghiệp",
  "major": "Hệ thống thông tin",
  "password": "Matkhau123"
}
```
**201 Created** (có `email_verified: false`)
```json
{ "status": "success", "message": "Đăng ký thành công",
  "data": { "user_id": 1, "student_id": "25520001", "email": "25520001@gm.uit.edu.vn",
            "full_name": "Hà Văn Nghiệp", "major": "Hệ thống thông tin", "email_verified": false,
            "created_at": "2026-11-08T12:00:00" } }
```
Lỗi: `409` (email/MSSV đã tồn tại), `422` (sai định dạng), `429` (rate limit),
`503` nếu gửi email thất bại. Khi `503`, tài khoản và token hash đã được lưu;
đăng nhập để yêu cầu gửi lại email. Token thô chỉ được gửi qua email.

### Đăng nhập — `POST /api/auth/login`
```json
{ "email": "25520001@gm.uit.edu.vn", "password": "Matkhau123" }
```
**200 OK**
```json
{ "status": "success", "data": { "user_id": 1, "major": "Hệ thống thông tin" } }
```
Đồng thời trả `Set-Cookie: access_token=...; HttpOnly; Secure; SameSite=Lax; Path=/`.
Tài khoản chưa xác minh nhận `403 {"detail":"EMAIL_NOT_VERIFIED"}` cùng một
cookie giới hạn chỉ dùng cho resend verification, cập nhật email hoặc logout;
các API marketplace trả `403` cho đến khi xác minh. Sai email/mật khẩu trả
`401` với cùng một thông báo. Rate limit trả `429`.

### Xác minh email — `POST /api/auth/verify-email`
```json
{ "token": "<token nhận trong email>" }
```
Token là ngẫu nhiên mật mã, chỉ hash được lưu, hết hạn theo cấu hình và chỉ
dùng một lần. Thành công trả `{ "status": "success", "message": "..." }`.
Token sai, hết hạn, đã dùng hoặc bị vô hiệu hóa trả `400` với detail
`EMAIL_VERIFICATION_INVALID_OR_EXPIRED`; email đã được tài khoản khác sử dụng
trả `409 EMAIL_ALREADY_IN_USE`. Rate limit trả `429` và `Retry-After`.

### Gửi lại email xác minh — `POST /api/auth/resend-verification` 🔒
Yêu cầu cookie phiên còn hợp lệ; account chưa xác minh có thể đăng nhập để
nhận cookie giới hạn. Không nhận email/user ID từ request, tránh dò tài khoản.
Trả `202` với thông báo chung; cooldown và rate limit được áp dụng. Verification
token không bao giờ có trong API response.

### Yêu cầu đổi email — `POST /api/users/me/request-email-change` 🔒
Body yêu cầu mật khẩu hiện tại và email mới thuộc `@gm.uit.edu.vn`,
với phần trước `@` trùng MSSV của tài khoản:
```json
{ "current_password": "MatkhauCu123", "new_email": "25520001@gm.uit.edu.vn" }
```
Địa chỉ email hiện tại được giữ nguyên cho tới khi email mới được xác minh.
Yêu cầu email khác MSSV bị từ chối `400`. Yêu cầu này thu hồi các phiên hiện
tại và gửi token tới email mới. Tài khoản chưa xác minh cũng có thể dùng cookie
giới hạn sau khi đăng nhập và xác thực mật khẩu hiện tại.

### Đăng xuất — `POST /api/auth/logout`
Xóa cookie phiên bằng `Set-Cookie` hết hạn. Khi gửi từ trình duyệt, request phải
có `Origin` nằm trong `CORS_ORIGINS`; cookie được gửi tự động cùng request.
Logout tăng `session_version` trong database, lập tức thu hồi mọi JWT của tài
khoản trên mọi thiết bị/worker; xóa cookie phía trình duyệt không thay thế bước
thu hồi phía server. JWT cũ hoặc thiếu claim phiên bị từ chối.

### Thông tin tài khoản — `GET /api/users/me` 🔒
Trả về thông tin tài khoản hiện tại, gồm email và MSSV; endpoint này yêu cầu
cookie phiên hợp lệ và email đã xác minh. Response có `email_verified`.

### Cập nhật hồ sơ cá nhân — `PATCH /api/users/me` 🔒
Chỉ cập nhật `full_name` và `major`; email và MSSV không thể thay đổi qua endpoint
này. Gửi `major: null` để xóa ngành học.
```json
{ "full_name": "Nguyễn Văn A", "major": "Kỹ thuật phần mềm" }
```
Trả về user hiện tại sau cập nhật. Body rỗng hoặc gửi các trường ngoài phạm vi
sẽ bị từ chối.

### Danh sách sản phẩm đã lưu — `GET /api/users/me/favorites` 🔒
Trả về danh sách riêng tư của tài khoản hiện tại, hỗ trợ `page` (mặc định 1)
và `page_size` (mặc định 20, tối đa 100). Danh sách được sắp xếp theo
`created_at DESC, product_id DESC`. Mỗi mục gồm `product_id`, `created_at`,
`status` hiện tại và thông tin sản phẩm an toàn. Với sản phẩm `Hidden`, API
giữ mục đã lưu nhưng trả `product: null` để không làm lộ tiêu đề, mô tả,
giá hoặc người bán. Danh tính tài khoản luôn lấy từ cookie, không nhận user ID
từ client.

### Lưu sản phẩm — `PUT /api/users/me/favorites/{product_id}` 🔒
Lưu sản phẩm đang hiển thị (`Available`, `Reserved` hoặc `Sold`). Tin
`Hidden` hoặc không tồn tại trả 404. Gọi lặp lại là idempotent; không thay
đổi thời điểm lưu ban đầu. Favorites chỉ thể hiện sự quan tâm, không giữ chỗ,
không tạo giao dịch và không thay đổi trạng thái sản phẩm.

### Bỏ lưu sản phẩm — `DELETE /api/users/me/favorites/{product_id}` 🔒
Xóa quan hệ lưu của tài khoản hiện tại; trả 204 cả khi mục chưa tồn tại.
Không ảnh hưởng tới sản phẩm hoặc Favorites của tài khoản khác.

### Đổi mật khẩu — `POST /api/users/me/change-password` 🔒
Phải gửi mật khẩu hiện tại để xác minh; mật khẩu mới dài tối thiểu 8 ký tự và
tối đa 72 byte UTF-8.
```json
{ "current_password": "MatkhauCu123", "new_password": "MatkhauMoi123" }
```
Sau khi đổi thành công, `session_version` tăng, mọi JWT cũ bị thu hồi và cookie
hiện tại bị xóa; người dùng phải đăng nhập lại. Lỗi `400` nếu mật khẩu hiện tại
không chính xác; `422` nếu dữ liệu mới không hợp lệ; `429` khi rate limit.

### Rate limiting
Register, login, resend/verify email, request email change, password change,
logout và gửi review report dùng fixed-window limit theo IP và định danh tài
khoản phù hợp. Hạn mức cấu hình bằng `RATE_LIMIT_*`; định danh lưu bằng HMAC,
không lưu email/IP dạng thô. Counter nằm trong bảng dùng chung
`RATE_LIMIT_BUCKETS` của database để áp dụng xuyên nhiều worker/instance.
Request vượt hạn trả `429` và `Retry-After`.

### Ảnh sản phẩm
`POST /api/products/{product_id}/media` nhận multipart `file`; chỉ seller verified
sở hữu sản phẩm Available, không bị held và không có giao dịch đang mở mới được
tải ảnh. Tối đa 8 ảnh, 10 MiB mỗi file, JPEG/PNG/WebP, tối đa 8000 pixels theo
chiều và 40 megapixels.

`PATCH /api/products/{product_id}/media/order` nhận
`{"media_ids":[...]}` chứa đủ và duy nhất mọi media active.
`PATCH /api/products/{product_id}/media/{media_id}/cover` đặt một cover duy nhất.
`DELETE /api/products/{product_id}/media/{media_id}` chuyển metadata sang
`PendingDeletion` và chạy cleanup storage retry-safe.

Product API responses include `media` metadata và URL truy cập ngắn hạn.
Presigned URL không được lưu trong database.

### Lịch sử trả báo cáo kiểm duyệt
`POST /api/moderation/review-reports/{report_id}/release` vẫn yêu cầu
`{"reason":"..."}` và chỉ người đang giữ assignment mới được release. Reason được
trim và lưu cùng transaction transition trong lịch sử append-only
`review_report_releases` / `REVIEW_REPORT_RELEASES`. Moderator report detail và
admin review detail trả `releases`; public API không trả release reason.

### Trang cá nhân công khai — `GET /api/users/{user_id}/public-profile`
Trả về `user_id`, họ tên, ngành học, ngày tham gia, điểm uy tín, số review và
số giao dịch hoàn tất. Không trả email, MSSV hoặc dữ liệu xác thực.

### Tin đăng công khai của người dùng — `GET /api/users/{user_id}/products`
Trả về tin `Available` và `Sold` của người dùng, hỗ trợ phân trang và bộ lọc
`status=Available|Sold`. Tin `Hidden` và `Reserved` không xuất hiện trên
trang cá nhân công khai.

### Điểm uy tín — `GET /api/users/{user_id}/reputation`
Điểm là trung bình cộng của các đánh giá thật mà người dùng nhận được, làm tròn
một chữ số thập phân. Khi chưa có đánh giá, `score` là `null`,
`review_count` bằng 0 và nhãn là `Chưa có đánh giá`. `rating_distribution`
luôn có số lượng cho từng mức 1–5. Các trường `completed_sales` và
`total_sales` tiếp tục phản ánh lịch sử bán hàng của người dùng.

### Danh sách đánh giá nhận được — `GET /api/users/{user_id}/reviews`
Endpoint công khai, trả về đánh giá thật theo thời gian mới nhất trước; mỗi
mục gồm người đánh giá, sản phẩm, điểm, bình luận và thời điểm tạo/cập nhật.

### Gửi đánh giá — `POST /api/transactions/{transaction_id}/reviews` 🔒
Chỉ buyer hoặc seller của giao dịch `Completed` được đánh giá người còn lại.
Mỗi bên chỉ có một đánh giá trên mỗi giao dịch. Client chỉ gửi `rating` từ 1
đến 5 và `comment` tùy chọn tối đa 1000 ký tự; danh tính hai bên được lấy từ
JWT và giao dịch, không nhận từ client.

### Sửa đánh giá — `PATCH /api/reviews/{review_id}` 🔒
Chỉ tác giả được sửa đánh giá của mình. Có thể cập nhật `rating`, `comment`
hoặc cả hai; gửi `comment: null` để xóa nội dung bình luận. Không có API xóa
đánh giá trong Step 5.

---

## 2. Danh mục & Sản phẩm

### `GET /api/categories`
```json
{ "status": "success", "data": [ { "category_id": 1, "category_name": "Giáo trình" } ] }
```

### Danh sách sản phẩm — `GET /api/products`
| Tham số | Mặc định | Ghi chú |
|---|---|---|
| `category_id` | — | lọc theo danh mục |
| `status` | `Available` | Chỉ `Available` được liệt kê công khai; giá trị khác → 400 |
| `q` | — | tìm theo tiêu đề (chứa từ khoá, không phân biệt hoa thường; tối đa 100 ký tự) |
| `condition` | — | lọc chính xác theo `Brand New`, `Like New`, `Good` hoặc `Fair` |
| `min_price` | — | giá tối thiểu, bao gồm biên; từ 0 đến 99.999.999,99; tối đa 2 chữ số thập phân |
| `max_price` | — | giá tối đa, bao gồm biên; cùng giới hạn với `min_price` |
| `sort` | `newest` | `newest`, `price_asc` hoặc `price_desc` |
| `page` | 1 | ≥ 1 |
| `page_size` | 20 | 1–100 |

Nếu đồng thời truyền `min_price` và `max_price`, giá tối thiểu phải nhỏ hơn hoặc bằng giá tối đa; ngược lại API trả 422. Tất cả bộ lọc được áp dụng trong truy vấn server trước khi đếm tổng và phân trang. Sắp xếp giá dùng thời gian đăng mới nhất rồi `product_id` giảm dần làm tiêu chí phụ để kết quả ổn định. **200 OK**
```json
{ "status": "success",
  "data": [ { "product_id": 15, "category_id": 3, "title": "Bàn phím cơ ATK V75X", "description": null,
              "price": 1200000.0, "condition": "Like New", "status": "Available",
              "created_at": "2026-11-01T09:30:00",
              "seller": { "user_id": 10, "full_name": "Nguyễn Văn A" } } ],
  "pagination": { "current_page": 1, "page_size": 20, "total_items": 87, "total_pages": 5 } }
```

### Chi tiết — `GET /api/products/{product_id}`
`{"status": "success", "data": { ...một sản phẩm như trên... }}`. `404` nếu không tồn tại hoặc đã ẩn.

### Đăng bán — `POST /api/products` 🔒
`condition` ∈ `Brand New | Like New | Good | Fair`; `0 ≤ price ≤ 99999999.99`.
```json
{ "category_id": 1, "title": "Giáo trình Cấu trúc dữ liệu và Giải thuật",
  "description": "Sách còn mới, tặng kèm đề cương ôn thi", "price": 45000, "condition": "Good" }
```
**201 Created**
```json
{ "status": "success", "message": "Product listed successfully", "data": { "product_id": 16 } }
```
Lỗi: `401`, `404` (danh mục không tồn tại), `422`.

### Sản phẩm của tôi — `GET /api/products/mine` 🔒
Trả về các sản phẩm do người dùng hiện tại đăng. Hỗ trợ `status`, `page` và
`page_size`; sản phẩm `Hidden` chỉ xuất hiện ở endpoint riêng này khi người dùng
là chủ sở hữu.

### Cập nhật hoặc ẩn sản phẩm — `PATCH /api/products/{product_id}` 🔒
Chỉ chủ sở hữu mới có thể cập nhật. Có thể cập nhật `category_id`, `title`,
`description`, `price`, `condition` và `status`. Sản phẩm `Reserved` hoặc `Sold` không thể
chỉnh sửa. Chủ sở hữu vẫn có thể xem `Reserved` trong `/api/products/mine`.
`status` chỉ được chuyển giữa `Available` và `Hidden`; không thể tự chuyển tin
đăng thành `Sold` nếu không có giao dịch.

---

## 3. Giao dịch (Transactions) 🔒

### Gửi yêu cầu mua — `POST /api/transactions`
Người mua gửi yêu cầu; sản phẩm chuyển `Available → Reserved` và giao dịch
được tạo ở trạng thái `Pending` trong cùng transaction. Seller phải chấp nhận
hoặc từ chối yêu cầu. `amount` được phép thấp hơn giá niêm yết nhưng không được
cao hơn.
```json
{ "product_id": 15, "amount": 1150000 }
```
**201 Created** trả về transaction `Pending`, hai trường
`buyer_confirmed_at` và `seller_confirmed_at` ban đầu là `null`.
Lỗi: `400` (tự mua / giá cao hơn niêm yết), `404`, `409` (không còn Available
hoặc đã được giữ chỗ), `422`.

### Seller chấp nhận — `POST /api/transactions/{transaction_id}/accept` 🔒
Chỉ seller của sản phẩm được chuyển `Pending → Accepted`. Sản phẩm vẫn ở
trạng thái `Reserved`.

### Seller từ chối — `POST /api/transactions/{transaction_id}/reject` 🔒
Chỉ seller được từ chối giao dịch `Pending`. Giao dịch thành `Cancelled`, sản
phẩm quay về `Available`.

### Một bên hủy — `POST /api/transactions/{transaction_id}/cancel` 🔒
Buyer hoặc seller có thể hủy giao dịch ở `Pending` hoặc `Accepted`. Nếu một
bên đã xác nhận trước đó thì timestamp đó cũng bị xóa; sản phẩm được mở bán lại.
Không thể hủy giao dịch `Completed`.

### Xác nhận hoàn tất — `POST /api/transactions/{transaction_id}/confirm-completion` 🔒
Buyer và seller phải tự xác nhận riêng sau khi tự bàn giao/thanh toán bên ngoài
nền tảng. Xác nhận đầu tiên lưu timestamp nhưng giao dịch vẫn là `Accepted`.
Chỉ khi cả hai bên xác nhận, giao dịch mới thành `Completed` và sản phẩm thành
`Sold`. Một tài khoản không thể xác nhận thay bên kia.

### Lịch sử — `GET /api/transactions/purchases` và `GET /api/transactions/sales` 🔒
Trả về các giao dịch buyer/seller tham gia, trạng thái, thông tin hai bên và
hai timestamp xác nhận.

Trường `my_review` trong lịch sử mua/bán trả về đánh giá do tài khoản hiện
tại viết cho giao dịch đó, hoặc `null` nếu chưa đánh giá.

Trạng thái nghiệp vụ:

- Transaction: `Pending → Accepted → Completed`, hoặc `Pending/Accepted → Cancelled`.
- Product: `Available → Reserved → Sold`; từ `Reserved` về `Available` khi
  seller từ chối hoặc một bên hủy.
- Chỉ giao dịch `Completed` mới đủ điều kiện đánh giá. Các giao dịch
  `Completed` có từ trước Step 5 cũng được đánh giá; timestamp xác nhận cũ
  không bắt buộc phải có.


---

## Product reports (DB-6B)

### Submit a product report

POST /api/reports — requires the signed-in UIT student cookie.

Request fields:

- target_product_id: positive product ID.
- reason_code: one of PROHIBITED_ITEM, MISLEADING_LISTING, SUSPECTED_SCAM, SPAM_OR_DUPLICATE, OTHER.
- description: optional plain-text context, maximum 500 characters.

The server derives the reporter from the authenticated session. Clients cannot supply a reporter ID, status, assignment or decision. Only publicly visible Available and Sold listings are eligible; missing, Hidden and Reserved listings are rejected, as are self-reports.

A reporter may have one open (Submitted) report per product and may create at most five reports in a rolling 24-hour window. The response contains a receipt and Submitted state only. It does not reveal the reporter identity or description, and submission does not hide the product, notify the seller, create a transaction or apply a sanction.

DB-6B does not expose a report-list endpoint, moderator queue, moderation decision API, account report, attachment upload, role provisioning, account suspension or appeals. Report and decision retention duration remains a separate policy decision.

## Review reports and moderation (DB-6C)

Review reporting is separate from product reporting. Review moderation endpoints
use the authenticated student cookie; report ownership and moderator assignment
are always derived by the server.

### Submit and track a review report

- `POST /api/reviews/{review_id}/reports` 🔒 accepts `reason_code` (non-empty,
  at most 32 characters) and optional plain-text `description` (at most 500
  characters). The server rejects a missing review (`404`), a report of one's
  own review (`400`), an already-hidden review (`409`), and a duplicate active
  report by the same user (`409`). `reason_code` is a string, not a server-side
  enum; the UI's choices are presets. Both text fields are trimmed and blank
  descriptions become `null`. A successful `201` response is
  `{status, message, data}` where `data` contains `report_id`, `review_id`,
  `reason_code`, `description`, `status`, `submitted_at`, `updated_at`,
  `resolved_at`, and `resolution_code`.
- `GET /api/reviews/reports/mine` 🔒 returns only the current user's reports,
  newest first, with status, submission/update/resolution timestamps, and
  resolution code. Its `data` is a list of the same report fields; it does not
  include reporter identity, moderator assignment, or resolution notes.

Report statuses are `Submitted`, `InReview`, `Escalated`, `Dismissed`, and
`Actioned`. Active statuses are `Submitted`, `InReview`, and `Escalated`.

### Moderator queue and decisions

The following endpoints require `MODERATOR` or `ADMIN`:

- `GET /api/moderation/review-reports` accepts optional `status`, `page` (default
  1, minimum 1), and `page_size` (default 20, range 1–100). `status` must be
  one of the report statuses above. Without `status`, it returns only active
  reports; with a status it filters exactly that status. The
  `{status, data, pagination}` envelope contains queue entries with
  `report_id`, `review_id`, `reason_code`, `description`, `status`,
  `submitted_at`, `updated_at`, `assigned_moderator_user_id`,
  `assigned_moderator_name`, `review_started_at`, `resolved_at`, and
  `resolution_code`. Pagination contains `current_page`, `page_size`,
  `total_items`, and `total_pages`.
- `GET /api/moderation/review-reports/{report_id}` returns report details,
  review and transaction context, moderation visibility, and action history in
  `{status, message, data}`. `data` extends the queue report with `review`
  (`review_id`, `transaction_id`, `reviewer_id`, `reviewee_id`, `rating`,
  `comment`, `created_at`, `updated_at`), `transaction` (`transaction_id`,
  `product_id`, `buyer_id`, `status`, `amount`), `moderation.status`
  (`Visible` or `Hidden`), and `actions` (moderation action ID, optional report
  ID, administrator ID, action type, reason, and timestamp). Reporter identity
  and resolution notes are not returned.
- `POST /api/moderation/review-reports/{report_id}/claim` has no request body.
  It claims an unassigned `Submitted` report. An `ADMIN` may also claim an
  unassigned `Escalated` report. Repeating the request for an `InReview` report
  already assigned to the caller returns its detail; another moderator receives
  `409`. The response uses the report-detail envelope.
- `POST /api/moderation/review-reports/{report_id}/release` accepts a required
  trimmed `reason` (1–1000 characters) and returns the caller's assigned
  `InReview` report to `Submitted`, clearing assignment and resolution fields.
  The endpoint currently validates but does not persist the release reason or
  create a release audit event. It returns the report-detail envelope.
- `POST /api/moderation/review-reports/{report_id}/decision` accepts `decision`
  (`Dismiss` or `Escalate`) and required trimmed `reason` (1–1000 characters).
  Only the assigned moderator may decide an `InReview` report; other statuses
  or assignments are rejected. Dismissal resolves it as `Dismissed` and stores
  the reason as the resolution note. Escalation stores an escalation event
  (actor, reason, timestamp), clears assignment, and changes the report to
  `Escalated`. It returns the report-detail envelope.

### Administrator review visibility controls

These endpoints require `ADMIN`:

- `GET /api/moderation/reviews/{review_id}` returns review context, both parties,
  related reports, moderation actions, and escalation history in
  `{status, data}`. `data` contains the review and transaction fields described
  above; `reviewer` and `reviewee` contain only `user_id` and `full_name`;
  `moderation` contains `status`; `reports` contains queue report fields;
  `actions` contains action IDs, optional report ID, administrator ID, action
  type, reason and timestamp; `escalations` contains escalation ID, report ID,
  optional actor ID/reason/timestamp, and `is_legacy`. Legacy escalation rows
  may have `null` actor and timestamp.
- `POST /api/moderation/reviews/{review_id}/hide` accepts a required `reason`
  (trimmed, 1–1000 characters), optional positive `report_id`, and optional
  `internal_note` (maximum 1000 characters). A supplied report must
  belong to the review and still be active; it is then resolved as `Actioned`.
  `reason` is stored in moderation state and the append-only action history.
  `internal_note` is stored as the report resolution note only when an active
  `report_id` is supplied; without it the note is ignored. The response is
  `{status, message}`.
- `POST /api/moderation/reviews/{review_id}/restore` accepts a required
  trimmed `reason` (1–1000 characters). Restore is rejected while any related
  report remains active. The reason is stored in moderation state and the
  append-only action history; the response is `{status, message}`.

Hide and restore operations write moderation action history. Hiding a review
does not delete the review record; public review history excludes hidden
reviews. These endpoints do not alter product-report behavior or provide user
account suspension.
