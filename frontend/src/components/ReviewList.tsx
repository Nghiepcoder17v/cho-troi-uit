import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { createPortal } from "react-dom";
import { ApiError, getMyReviewReports, submitReviewReport } from "../api";
import { useDialogFocus } from "../hooks/useDialogFocus";
import type { Review, ReviewReport } from "../types";

const reportReasons = [
  ["SPAM", "Spam hoặc quảng cáo"],
  ["HARASSMENT", "Quấy rối hoặc công kích cá nhân"],
  ["MISINFORMATION", "Thông tin sai lệch"],
  ["INAPPROPRIATE_CONTENT", "Nội dung không phù hợp"],
  ["OTHER", "Lý do khác"],
] as const;

export function ReviewList({
  reviews,
  emptyText,
  currentUserId = null,
}: {
  reviews: Review[];
  emptyText: string;
  currentUserId?: number | null;
}) {
  const [dialogReviewId, setDialogReviewId] = useState<number | null>(null);
  const [reportHistory, setReportHistory] = useState<{
    userId: number | null;
    loaded: boolean;
    activeReviewIds: Set<number>;
    error: string;
  }>(() => ({
    userId: currentUserId,
    loaded: currentUserId === null,
    activeReviewIds: new Set(),
    error: "",
  }));
  const [reportHistoryVersion, setReportHistoryVersion] = useState(0);
  const [blockedReports, setBlockedReports] = useState<Record<number, string>>({});

  useEffect(() => {
    if (currentUserId === null) {
      setReportHistory({ userId: null, loaded: true, activeReviewIds: new Set(), error: "" });
      setBlockedReports({});
      return;
    }

    let active = true;
    setReportHistory({
      userId: currentUserId,
      loaded: false,
      activeReviewIds: new Set(),
      error: "",
    });
    setBlockedReports({});
    getMyReviewReports().then((reports) => {
      if (!active) return;
      setReportHistory({
        userId: currentUserId,
        loaded: true,
        activeReviewIds: new Set(
          reports.filter((report) => isActiveReport(report)).map((report) => report.review_id),
        ),
        error: "",
      });
    }).catch((reason) => {
      if (!active) return;
      setReportHistory({
        userId: currentUserId,
        loaded: true,
        activeReviewIds: new Set(),
        error: reason instanceof Error ? reason.message : "Không thể kiểm tra báo cáo đã gửi.",
      });
    });
    return () => { active = false; };
  }, [currentUserId, reportHistoryVersion]);

  const reportHistoryMatchesUser = reportHistory.userId === currentUserId && reportHistory.loaded;

  if (!reviews.length) return <p className="muted review-empty">{emptyText}</p>;
  return <div className="review-list">
    {reviews.map((review) => <article className="review-item" key={review.review_id}>
      <div className="review-item-heading">
        <strong>{review.reviewer.full_name}</strong>
        <span className="review-stars" aria-label={`${review.rating} trên 5 sao`}>{"★".repeat(review.rating)}{"☆".repeat(5 - review.rating)}</span>
      </div>
      <small className="review-product">{review.product_title} · Giao dịch #{review.transaction_id} · {new Date(review.created_at).toLocaleDateString("vi-VN")}</small>
      {review.comment && <p>{review.comment}</p>}
      {currentUserId !== null && review.reviewer_id !== currentUserId && (
        <div className="review-report-action">
          {!reportHistoryMatchesUser
            ? <span className="muted" role="status">Đang kiểm tra báo cáo…</span>
            : reportHistory.error
              ? <span className="review-report-history-error" role="alert">
                {reportHistory.error}
                <button type="button" className="text-button" onClick={() => setReportHistoryVersion((version) => version + 1)}>Thử lại</button>
              </span>
              : reportHistory.activeReviewIds.has(review.review_id)
                ? <button type="button" className="text-button review-report-confirmation" aria-disabled="true" role="status">Đang xử lý báo cáo</button>
                : blockedReports[review.review_id]
                  ? <button type="button" className="text-button review-report-history-error" aria-disabled="true" role="status">{blockedReports[review.review_id]}</button>
                  : <button
              type="button"
              className="text-button"
              onClick={() => setDialogReviewId(review.review_id)}
            >Báo cáo</button>}
        </div>
      )}
    </article>)}
    {dialogReviewId !== null && <ReviewReportDialog
      reviewId={dialogReviewId}
      onClose={() => setDialogReviewId(null)}
      onSubmitted={(reviewId) => {
        setReportHistory((current) => current.userId === currentUserId
          ? {
            ...current,
            activeReviewIds: new Set(current.activeReviewIds).add(reviewId),
          }
          : current);
        setDialogReviewId(null);
      }}
      onConflict={(reviewId, message) => {
        setBlockedReports((current) => ({ ...current, [reviewId]: message }));
      }}
    />}
  </div>;
}

function isActiveReport(report: ReviewReport) {
  return report.status === "Submitted" || report.status === "InReview" || report.status === "Escalated";
}

function ReviewReportDialog({
  reviewId,
  onClose,
  onSubmitted,
  onConflict,
}: {
  reviewId: number;
  onClose: () => void;
  onSubmitted: (reviewId: number) => void;
  onConflict: (reviewId: number, message: string) => void;
}) {
  const dialogRef = useRef<HTMLElement>(null);
  const submissionInFlight = useRef(false);
  const [reasonCode, setReasonCode] = useState<(typeof reportReasons)[number][0]>("SPAM");
  const [description, setDescription] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useState("");
  const closeDialog = () => {
    if (!submitting) onClose();
  };
  useDialogFocus(dialogRef, closeDialog);

  const submitReport = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submissionInFlight.current || conflict) return;
    submissionInFlight.current = true;
    setSubmitting(true);
    setError("");
    try {
      await submitReviewReport(reviewId, {
        reason_code: reasonCode,
        description: description.trim() || undefined,
      });
      onSubmitted(reviewId);
    } catch (reason) {
      if (reason instanceof ApiError) {
        if (reason.status === 409) {
          setConflict(true);
          onConflict(reviewId, reason.message);
        }
        const messages: Record<number, string> = {
          400: "Bạn không thể báo cáo đánh giá của chính mình.",
          401: "Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
          404: "Không tìm thấy đánh giá này.",
          409: reason.message || "Bạn đã gửi báo cáo đang xử lý cho đánh giá này.",
        };
        setError(messages[reason.status] ?? reason.message);
      } else {
        setError(reason instanceof Error ? reason.message : "Không thể gửi báo cáo đánh giá.");
      }
    } finally {
      submissionInFlight.current = false;
      setSubmitting(false);
    }
  };

  return createPortal(
    <div
      className="review-report-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) closeDialog();
      }}
    >
      <section
        ref={dialogRef}
        className="review-report-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="review-report-title"
        tabIndex={-1}
      >
        <div className="admin-panel-heading">
          <div><p className="eyebrow">PHẢN HỒI CỘNG ĐỒNG</p><h2 id="review-report-title">Báo cáo đánh giá #{reviewId}</h2></div>
          <button type="button" className="close-button" aria-label="Đóng" onClick={closeDialog} disabled={submitting}>×</button>
        </div>
        <form className="review-report-form" onSubmit={(event) => void submitReport(event)}>
          <label htmlFor={`review-report-reason-${reviewId}`}>Lý do báo cáo</label>
          <select
            id={`review-report-reason-${reviewId}`}
            value={reasonCode}
            onChange={(event) => setReasonCode(event.target.value as (typeof reportReasons)[number][0])}
            required
          >
            {reportReasons.map(([code, label]) => <option key={code} value={code}>{label}</option>)}
          </select>
          <label htmlFor={`review-report-description-${reviewId}`}>Mô tả bổ sung <span>(không bắt buộc)</span></label>
          <textarea
            id={`review-report-description-${reviewId}`}
            value={description}
            onChange={(event) => setDescription(event.target.value.slice(0, 500))}
            maxLength={500}
            rows={4}
            aria-describedby={`review-report-description-count-${reviewId}`}
          />
          <small id={`review-report-description-count-${reviewId}`} className="review-report-count">{description.length}/500 ký tự</small>
          {error && <p className="form-error" role="alert">{error}</p>}
          <div className="review-report-form-actions">
            <button type="button" className="outline-button" onClick={closeDialog} disabled={submitting}>Hủy</button>
            <button type="submit" className="dark-button" disabled={submitting || conflict || !reasonCode}>
              {submitting ? "Đang gửi…" : "Gửi báo cáo"}
            </button>
          </div>
        </form>
      </section>
    </div>,
    document.body,
  );
}
