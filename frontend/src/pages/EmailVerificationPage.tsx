import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, verifyEmail } from "../api";

export function EmailVerificationPage({ onLogin }: { onLogin: () => void }) {
  const [token] = useState(() => new URLSearchParams(window.location.search).get("token") ?? "");
  const [loading, setLoading] = useState(false);
  const [verified, setVerified] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (window.location.search) {
      window.history.replaceState(null, "", "/verify-email");
    }
  }, []);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setLoading(true);
    setError("");
    try {
      await verifyEmail(token);
      setVerified(true);
    } catch (reason) {
      const message = reason instanceof ApiError && reason.status === 400
        ? "Liên kết không hợp lệ, đã hết hạn hoặc đã được sử dụng. Hãy đăng nhập để yêu cầu liên kết mới."
        : reason instanceof Error
          ? reason.message
          : "Không thể xác minh email. Vui lòng thử lại.";
      setError(message);
    } finally {
      setLoading(false);
    }
  };

  return <main className="verification-page">
    <section className="verification-card">
      <p className="eyebrow">CHỢ TRỜI UIT · BẢO MẬT TÀI KHOẢN</p>
      <h1>{verified ? "Email đã xác minh." : "Xác minh email UIT."}</h1>
      {verified
        ? <p role="status">Bạn có thể đăng nhập để sử dụng marketplace.</p>
        : <p>Liên kết xác minh chỉ dùng một lần và có thời hạn.</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
      {!verified && <form onSubmit={(event) => void submit(event)}>
        <button type="submit" className="dark-button" disabled={!token || loading}>
          {loading ? "Đang xác minh..." : "Xác minh email"}
        </button>
      </form>}
      {!token && !verified && <p className="form-error" role="alert">Thiếu liên kết xác minh. Hãy đăng nhập để gửi lại email.</p>}
      <button type="button" className="outline-button" onClick={onLogin}>Đến đăng nhập</button>
    </section>
  </main>;
}
