import { useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  ApiError,
  getMe,
  login,
  register,
  requestEmailChange,
  resendEmailVerification,
} from "../api";
import { useDialogFocus } from "../hooks/useDialogFocus";
import type { User } from "../types";

type AuthMode = "login" | "register";

type AuthModalProps = {
  mode: AuthMode;
  onClose: () => void;
  onModeChange: (mode: AuthMode) => void;
  onAuthenticated: (user: User) => void;
};

export function AuthModal({ mode, onClose, onModeChange, onAuthenticated }: AuthModalProps) {
  const dialogRef = useRef<HTMLFormElement>(null);
  const [form, setForm] = useState({ email: "", student_id: "", full_name: "", major: "", password: "" });
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [verificationRequired, setVerificationRequired] = useState(false);
  const [resending, setResending] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [newEmail, setNewEmail] = useState("");
  const [currentPassword, setCurrentPassword] = useState("");
  const [emailUpdating, setEmailUpdating] = useState(false);
  const [emailChangeSubmitted, setEmailChangeSubmitted] = useState(false);
  useDialogFocus(dialogRef, onClose);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError("");
    setMessage("");
    setSubmitting(true);
    try {
      if (mode === "register") {
        await register(form);
        setMessage("Tài khoản đã được tạo. Hãy xác minh email UIT trước khi sử dụng marketplace.");
      }
      await login(form.email, form.password);
      onAuthenticated(await getMe());
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 403 && reason.message === "EMAIL_NOT_VERIFIED") {
        setVerificationRequired(true);
        setMessage("Email chưa được xác minh. Hãy kiểm tra hộp thư UIT để tiếp tục.");
        return;
      }
      setError(reason instanceof Error ? reason.message : "Thông tin chưa hợp lệ");
    } finally {
      setSubmitting(false);
    }
  };

  const resend = async () => {
    setResending(true);
    setError("");
    setMessage("");
    try {
      await resendEmailVerification();
      setMessage("Nếu tài khoản cần xác minh, email hướng dẫn sẽ được gửi đến địa chỉ phù hợp.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Không thể gửi email xác minh");
    } finally {
      setResending(false);
    }
  };

  const submitEmailChange = async () => {
    setEmailUpdating(true);
    setError("");
    setMessage("");
    try {
      await requestEmailChange({ current_password: currentPassword, new_email: newEmail });
      setEmailChangeSubmitted(true);
      setMessage("Đã gửi xác minh đến email mới. Email cũ vẫn được giữ đến khi xác minh.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Không thể yêu cầu đổi email");
    } finally {
      setEmailUpdating(false);
    }
  };

  return <div className="modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
    <form ref={dialogRef} className="auth-modal" role="dialog" aria-modal="true" aria-labelledby="auth-modal-title" tabIndex={-1} onSubmit={(event) => void submit(event)}>
      <button type="button" className="close-button" aria-label="Đóng cửa sổ đăng nhập" onClick={onClose}>×</button>
      <p className="eyebrow">{verificationRequired ? "XÁC MINH EMAIL" : mode === "login" ? "Chào mừng trở lại" : "Tham gia cộng đồng"}</p>
      <h2 id="auth-modal-title">{verificationRequired ? "Xác minh tài khoản." : mode === "login" ? "Đăng nhập." : "Tạo tài khoản."}</h2>
      {message && <div className="form-success" role="status">{message}</div>}
      {error && <div className="form-error" role="alert">{error}</div>}
      {verificationRequired ? <>
        <p>Marketplace chỉ dành cho tài khoản đã xác minh email sinh viên UIT.</p>
        {!emailChangeSubmitted && <>
          <button type="button" className="dark-button submit-button" disabled={resending} onClick={() => void resend()}>
            {resending ? "Đang gửi..." : "Gửi lại email xác minh"}
          </button>
          <label>Email UIT mới<input type="email" autoComplete="email" value={newEmail} onChange={(event) => setNewEmail(event.target.value)} placeholder="mssv@gm.uit.edu.vn" /></label>
          <label>Mật khẩu hiện tại<input type="password" autoComplete="current-password" value={currentPassword} onChange={(event) => setCurrentPassword(event.target.value)} /></label>
          <button type="button" className="outline-button" disabled={emailUpdating || !newEmail || !currentPassword} onClick={() => void submitEmailChange()}>
            {emailUpdating ? "Đang gửi..." : "Xác minh địa chỉ email mới"}
          </button>
        </>}
        {emailChangeSubmitted && <button type="button" className="dark-button submit-button" onClick={() => {
          setForm({ ...form, email: newEmail, password: "" });
          setVerificationRequired(false);
          setEmailChangeSubmitted(false);
          setMessage("Sau khi xác minh email mới, hãy đăng nhập bằng địa chỉ đó.");
        }}>Đăng nhập sau khi xác minh</button>}
        <p className="switch-auth"><button type="button" onClick={() => { setVerificationRequired(false); setMessage(""); setError(""); }}>Thử tài khoản khác</button></p>
      </> : <>
        {mode === "register" && <>
          <label>Họ và tên<input required autoComplete="name" value={form.full_name} onChange={(event) => setForm({ ...form, full_name: event.target.value })} /></label>
          <label>MSSV<input required pattern="\d{8}" inputMode="numeric" autoComplete="username" value={form.student_id} onChange={(event) => setForm({ ...form, student_id: event.target.value })} placeholder="25520001" /></label>
          <label>Ngành học<input autoComplete="organization-title" value={form.major} onChange={(event) => setForm({ ...form, major: event.target.value })} /></label>
        </>}
        <label>Email UIT<input required type="email" autoComplete="email" value={form.email} onChange={(event) => setForm({ ...form, email: event.target.value })} placeholder="mssv@gm.uit.edu.vn" /></label>
        <label>Mật khẩu<input required minLength={8} type="password" autoComplete={mode === "login" ? "current-password" : "new-password"} value={form.password} onChange={(event) => setForm({ ...form, password: event.target.value })} /></label>
        <button type="submit" className="dark-button submit-button" disabled={submitting}>
          {submitting ? "Đang xử lý..." : mode === "login" ? "Đăng nhập ↗" : "Tạo tài khoản ↗"}
        </button>
        <p className="switch-auth">{mode === "login" ? "Chưa có tài khoản?" : "Đã có tài khoản?"} <button type="button" onClick={() => onModeChange(mode === "login" ? "register" : "login")}>{mode === "login" ? "Đăng ký" : "Đăng nhập"}</button></p>
      </>}
    </form>
  </div>;
}
