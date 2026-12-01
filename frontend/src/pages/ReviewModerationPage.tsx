import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  ApiError,
  claimReviewModerationReport,
  decideReviewModerationReport,
  getAdminReviewModerationDetail,
  getMyPermissions,
  getReviewModerationQueue,
  getReviewModerationReport,
  hideReview,
  releaseReviewModerationReport,
  restoreReview,
  type ReviewModerationDecision,
} from "../api";
import type {
  AdminRoleCode,
  ReviewModerationDetail,
  ReviewModerationQueueItem,
  ReviewModerationReportDetail,
  ReviewReportStatus,
} from "../types";

type PendingAction = "release" | "dismiss" | "escalate" | "hide" | "restore";

const statuses: { value: "open" | ReviewReportStatus; label: string }[] = [
  { value: "open", label: "Đang xử lý" },
  { value: "Submitted", label: "Đã gửi" },
  { value: "InReview", label: "Đang xem xét" },
  { value: "Escalated", label: "Đã chuyển cấp" },
  { value: "Dismissed", label: "Đã đóng" },
  { value: "Actioned", label: "Đã xử lý" },
];

const statusLabels: Record<ReviewReportStatus, string> = {
  Submitted: "Đã gửi",
  InReview: "Đang xem xét",
  Escalated: "Đã chuyển cấp",
  Dismissed: "Đã đóng",
  Actioned: "Đã xử lý",
};

const reasonLabels: Record<string, string> = {
  SPAM: "Spam hoặc quảng cáo",
  HARASSMENT: "Quấy rối hoặc công kích cá nhân",
  MISINFORMATION: "Thông tin sai lệch",
  INAPPROPRIATE_CONTENT: "Nội dung không phù hợp",
  OTHER: "Lý do khác",
};

function isUnresolved(status: ReviewReportStatus) {
  return status === "Submitted" || status === "InReview" || status === "Escalated";
}

function errorText(reason: unknown) {
  return reason instanceof Error ? reason.message : "Không thể hoàn tất thao tác.";
}

export function ReviewModerationPage({
  currentUserId,
  onAccessDenied,
}: {
  currentUserId: number;
  onAccessDenied: (message: string) => void;
}) {
  const [roleCodes, setRoleCodes] = useState<AdminRoleCode[]>([]);
  const [permissionsReady, setPermissionsReady] = useState(false);
  const [permissionError, setPermissionError] = useState("");
  const [filter, setFilter] = useState<"open" | ReviewReportStatus>("open");
  const [page, setPage] = useState(1);
  const [queue, setQueue] = useState<ReviewModerationQueueItem[]>([]);
  const [totalPages, setTotalPages] = useState(0);
  const [queueLoading, setQueueLoading] = useState(false);
  const [queueError, setQueueError] = useState("");
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [reportDetail, setReportDetail] = useState<ReviewModerationReportDetail | null>(null);
  const [adminDetail, setAdminDetail] = useState<ReviewModerationDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");
  const [pendingAction, setPendingAction] = useState<PendingAction | null>(null);
  const [actionReason, setActionReason] = useState("");
  const [internalNote, setInternalNote] = useState("");
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  const [refreshKey, setRefreshKey] = useState(0);
  const [detailRefreshKey, setDetailRefreshKey] = useState(0);

  const isAdmin = roleCodes.includes("ADMIN");
  const selectedIdRef = useRef(selectedId);
  selectedIdRef.current = selectedId;
  const clearProtectedData = useCallback((message: string) => {
    setQueue([]);
    setTotalPages(0);
    setSelectedId(null);
    setReportDetail(null);
    setAdminDetail(null);
    setPermissionsReady(false);
    onAccessDenied(message);
  }, [onAccessDenied]);

  useEffect(() => {
    let active = true;
    setPermissionsReady(false);
    setPermissionError("");
    getMyPermissions().then((permissions) => {
      if (!active) return;
      if (!permissions.role_codes.some((role) => role === "MODERATOR" || role === "ADMIN")) {
        onAccessDenied("Bạn không có quyền truy cập khu vực kiểm duyệt.");
        return;
      }
      setRoleCodes(permissions.role_codes);
      setPermissionsReady(true);
    }).catch((reason) => {
      if (!active) return;
      setPermissionError(errorText(reason));
      onAccessDenied("Không thể xác minh quyền kiểm duyệt. Vui lòng đăng nhập lại và thử lại.");
    });
    return () => { active = false; };
  }, [onAccessDenied]);

  useEffect(() => {
    if (!permissionsReady) return;
    let active = true;
    setQueueLoading(true);
    setQueueError("");
    const status = filter === "open" ? undefined : filter;
    getReviewModerationQueue({ status, page, page_size: 20 }).then((result) => {
      if (!active) return;
      const lastPage = Math.max(result.pagination.total_pages, 1);
      if (page > lastPage) {
        setQueue([]);
        setTotalPages(result.pagination.total_pages);
        setSelectedId(null);
        setReportDetail(null);
        setAdminDetail(null);
        setPage(lastPage);
        return;
      }
      setQueue(result.data);
      setTotalPages(result.pagination.total_pages);
      const currentSelectedId = selectedIdRef.current;
      if (currentSelectedId !== null && !result.data.some((item) => item.report_id === currentSelectedId)) {
        setSelectedId(null);
        setPendingAction(null);
        setActionError("");
        setReportDetail(null);
        setAdminDetail(null);
      }
    }).catch((reason) => {
      if (!active) return;
      setQueue([]);
      setTotalPages(0);
      setSelectedId(null);
      setPendingAction(null);
      setActionError("");
      setReportDetail(null);
      setAdminDetail(null);
      if (reason instanceof ApiError && (reason.status === 401 || reason.status === 403)) {
        clearProtectedData("Phiên đăng nhập hoặc quyền kiểm duyệt không còn hợp lệ.");
      } else {
        setQueueError(errorText(reason));
      }
    }).finally(() => {
      if (active) setQueueLoading(false);
    });
    return () => { active = false; };
  }, [permissionsReady, filter, page, refreshKey, clearProtectedData]);

  useEffect(() => {
    if (!permissionsReady || selectedId === null) return;
    let active = true;
    setDetailLoading(true);
    setDetailError("");
    setReportDetail(null);
    setAdminDetail(null);
    getReviewModerationReport(selectedId).then(async (report) => {
      const admin = isAdmin
        ? await getAdminReviewModerationDetail(report.data.review.review_id)
        : null;
      if (!active) return;
      setReportDetail(report.data);
      setAdminDetail(admin?.data ?? null);
    }).catch((reason) => {
      if (!active) return;
      setReportDetail(null);
      setAdminDetail(null);
      if (reason instanceof ApiError && (reason.status === 401 || reason.status === 403)) {
        clearProtectedData("Phiên đăng nhập hoặc quyền kiểm duyệt không còn hợp lệ.");
      } else {
        setDetailError(errorText(reason));
      }
    }).finally(() => {
      if (active) setDetailLoading(false);
    });
    return () => { active = false; };
  }, [permissionsReady, selectedId, isAdmin, detailRefreshKey, clearProtectedData]);

  const refreshDetails = useCallback(async () => {
    if (selectedId === null) return;
    setDetailError("");
    try {
      const report = await getReviewModerationReport(selectedId);
      setReportDetail(report.data);
      setAdminDetail(null);
      if (isAdmin) {
        const admin = await getAdminReviewModerationDetail(report.data.review.review_id);
        setAdminDetail(admin.data);
      }
    } catch (reason) {
      if (reason instanceof ApiError && (reason.status === 401 || reason.status === 403)) {
        clearProtectedData("Phiên đăng nhập hoặc quyền kiểm duyệt không còn hợp lệ.");
      }
      throw reason;
    }
  }, [selectedId, isAdmin, clearProtectedData]);

  const openAction = (action: PendingAction) => {
    setPendingAction(action);
    setActionReason("");
    setInternalNote("");
    setActionError("");
  };

  const submitAction = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!reportDetail || !pendingAction || actionBusy) return;
    setActionBusy(true);
    setActionError("");
    let actionSucceeded = false;
    try {
      if (pendingAction === "release") {
        await releaseReviewModerationReport(reportDetail.report_id, actionReason.trim());
      } else if (pendingAction === "dismiss" || pendingAction === "escalate") {
        const decision: ReviewModerationDecision = pendingAction === "dismiss" ? "Dismiss" : "Escalate";
        await decideReviewModerationReport(reportDetail.report_id, decision, actionReason.trim());
      } else if (pendingAction === "hide") {
        await hideReview(reportDetail.review_id, {
          reason: actionReason.trim(),
          ...(isUnresolved(reportDetail.status) ? { report_id: reportDetail.report_id } : {}),
          internal_note: internalNote.trim() || undefined,
        });
      } else {
        await restoreReview(reportDetail.review_id, actionReason.trim());
      }
      actionSucceeded = true;
    } catch (reason) {
      setActionError(errorText(reason));
      if (reason instanceof ApiError && (reason.status === 401 || reason.status === 403)) {
        clearProtectedData("Phiên đăng nhập hoặc quyền kiểm duyệt không còn hợp lệ.");
      } else if (reason instanceof ApiError && reason.status === 409) {
        void refreshDetails().catch((refreshReason) => setDetailError(errorText(refreshReason)));
        setRefreshKey((key) => key + 1);
      }
    }

    if (actionSucceeded) {
      setPendingAction(null);
      setActionReason("");
      try {
        await refreshDetails();
      } catch (reason) {
        setDetailError(errorText(reason));
      }
      setRefreshKey((key) => key + 1);
    }
    setActionBusy(false);
  };

  const claim = async () => {
    if (!reportDetail || actionBusy) return;
    setActionBusy(true);
    setActionError("");
    let actionSucceeded = false;
    try {
      await claimReviewModerationReport(reportDetail.report_id);
      actionSucceeded = true;
    } catch (reason) {
      setActionError(errorText(reason));
      if (reason instanceof ApiError && (reason.status === 401 || reason.status === 403)) {
        clearProtectedData("Phiên đăng nhập hoặc quyền kiểm duyệt không còn hợp lệ.");
      } else if (reason instanceof ApiError && reason.status === 409) {
        void refreshDetails().catch((refreshReason) => setDetailError(errorText(refreshReason)));
        setRefreshKey((key) => key + 1);
      }
    }
    if (actionSucceeded) {
      try {
        await refreshDetails();
      } catch (reason) {
        setDetailError(errorText(reason));
      }
      setRefreshKey((key) => key + 1);
    }
    setActionBusy(false);
  };

  const retryPermissions = () => {
    setPermissionError("");
    setPermissionsReady(false);
    getMyPermissions().then((permissions) => {
      if (!permissions.role_codes.some((role) => role === "MODERATOR" || role === "ADMIN")) {
        onAccessDenied("Bạn không có quyền truy cập khu vực kiểm duyệt.");
        return;
      }
      setRoleCodes(permissions.role_codes);
      setPermissionsReady(true);
    }).catch((reason) => setPermissionError(errorText(reason)));
  };

  const actionTitle: Record<PendingAction, string> = {
    release: "Trả báo cáo về hàng đợi",
    dismiss: "Đóng báo cáo",
    escalate: "Chuyển báo cáo cấp cao hơn",
    hide: "Ẩn đánh giá",
    restore: "Khôi phục đánh giá",
  };

  if (!permissionsReady) return <main className="moderation-page">
    <div className="moderation-page-header"><div><p className="eyebrow">TRUNG TÂM AN TOÀN</p><h1>Kiểm duyệt đánh giá</h1></div></div>
    {permissionError
      ? <div className="empty-state" role="alert">{permissionError}<button type="button" className="outline-button" onClick={retryPermissions}>Thử xác minh lại</button></div>
      : <div className="empty-state" role="status">Đang xác minh quyền truy cập…</div>}
  </main>;

  const canActOnReport = reportDetail?.status === "InReview"
    && reportDetail.assigned_moderator_user_id === currentUserId;
  const canClaim = reportDetail && (
    (reportDetail.status === "Submitted" && reportDetail.assigned_moderator_user_id === null)
    || (reportDetail.status === "Escalated"
      && isAdmin
      && reportDetail.assigned_moderator_user_id === null)
  );
  const hasOpenReports = Boolean(adminDetail?.reports.some((report) => isUnresolved(report.status)));
  const canRestore = isAdmin
    && adminDetail !== null
    && reportDetail?.moderation.status === "Hidden"
    && !hasOpenReports;

  return <main className="moderation-page">
    <header className="moderation-page-header">
      <div><p className="eyebrow">TRUNG TÂM AN TOÀN</p><h1>Kiểm duyệt đánh giá</h1><p>Tiếp nhận báo cáo, ghi nhận quyết định và theo dõi lịch sử xử lý.</p></div>
      <span className="moderation-role-badge">{isAdmin ? "ADMIN" : "MODERATOR"}</span>
    </header>
    <div className="moderation-toolbar">
      <label htmlFor="moderation-status-filter">Trạng thái</label>
      <select id="moderation-status-filter" value={filter} onChange={(event) => {
        setFilter(event.target.value as typeof filter);
        setPage(1);
        setSelectedId(null);
        setPendingAction(null);
        setActionError("");
        setQueue([]);
        setTotalPages(0);
        setReportDetail(null);
        setAdminDetail(null);
      }} disabled={actionBusy}>
        {statuses.map((status) => <option key={status.value} value={status.value}>{status.label}</option>)}
      </select>
      <button type="button" className="outline-button" onClick={() => setRefreshKey((key) => key + 1)} disabled={queueLoading || actionBusy}>Làm mới</button>
      <span className="moderation-result-count">{queue.length} báo cáo trên trang</span>
    </div>
    <div className="moderation-workspace">
      <section className="moderation-queue-panel" aria-label="Danh sách báo cáo">
        <div className="moderation-panel-title"><h2>Hàng đợi</h2><span>{queueLoading ? "Đang tải…" : totalPages ? `Trang ${page}/${totalPages}` : "Không có trang"}</span></div>
        {queueError && <p className="form-error" role="alert">{queueError}<button type="button" className="text-button" onClick={() => setRefreshKey((key) => key + 1)}>Thử lại</button></p>}
        {!queueLoading && !queueError && !queue.length && <p className="muted moderation-empty">Không có báo cáo ở trạng thái này.</p>}
        <div className="moderation-queue-list">
          {queue.map((item) => <button
            type="button"
            className={`moderation-queue-item ${selectedId === item.report_id ? "is-selected" : ""}`}
            key={item.report_id}
            onClick={() => {
              setSelectedId(item.report_id);
              setPendingAction(null);
              setActionReason("");
              setInternalNote("");
              setActionError("");
            }}
            aria-pressed={selectedId === item.report_id}
            disabled={queueLoading || actionBusy}
          >
            <span className={`review-report-status status-${item.status.toLowerCase()}`}>{statusLabels[item.status]}</span>
            <strong>Đánh giá #{item.review_id}</strong>
            <small>{reasonLabels[item.reason_code] ?? item.reason_code}</small>
            <small>{item.assigned_moderator_name
              ? `Đang nhận: ${item.assigned_moderator_name}`
              : "Chưa được nhận"}</small>
            <small>Gửi {new Date(item.submitted_at).toLocaleString("vi-VN")}</small>
          </button>)}
        </div>
        <div className="moderation-pagination">
          <button type="button" className="outline-button" disabled={page <= 1 || queueLoading || actionBusy} onClick={() => {
            setSelectedId(null);
            setPendingAction(null);
            setActionError("");
            setQueue([]);
            setReportDetail(null);
            setAdminDetail(null);
            setPage((value) => value - 1);
          }}>Trước</button>
          <button type="button" className="outline-button" disabled={!totalPages || page >= totalPages || queueLoading || actionBusy} onClick={() => {
            setSelectedId(null);
            setPendingAction(null);
            setActionError("");
            setQueue([]);
            setReportDetail(null);
            setAdminDetail(null);
            setPage((value) => value + 1);
          }}>Tiếp</button>
        </div>
      </section>
      <section className="moderation-detail-panel" aria-label="Chi tiết báo cáo">
        {selectedId === null ? <div className="moderation-detail-empty"><span aria-hidden="true">⚑</span><h2>Chọn báo cáo</h2><p>Chọn một mục trong hàng đợi để xem nội dung và các thao tác được phép.</p></div>
          : detailLoading ? <p className="muted" role="status">Đang tải chi tiết báo cáo…</p>
            : detailError ? <div className="empty-state" role="alert">{detailError}<button type="button" className="outline-button" onClick={() => setDetailRefreshKey((key) => key + 1)}>Làm mới</button></div>
              : reportDetail && <div className="moderation-detail-content">
                <header className="moderation-detail-heading">
                  <div><p className="eyebrow">BÁO CÁO #{reportDetail.report_id}</p><h2>Đánh giá #{reportDetail.review_id}</h2></div>
                  <span className={`review-report-status status-${reportDetail.status.toLowerCase()}`}>{statusLabels[reportDetail.status]}</span>
                </header>
                <div className="moderation-detail-grid">
                  <div><small>Lý do báo cáo</small><strong>{reasonLabels[reportDetail.reason_code] ?? reportDetail.reason_code}</strong></div>
                  <div><small>Gửi lúc</small><strong>{new Date(reportDetail.submitted_at).toLocaleString("vi-VN")}</strong></div>
                  <div><small>Người nhận</small><strong>{reportDetail.assigned_moderator_name ?? "Chưa có"}</strong></div>
                  <div><small>Giao dịch</small><strong>#{reportDetail.transaction.transaction_id}</strong></div>
                </div>
                {reportDetail.description && <div className="moderation-reason-copy"><small>Mô tả từ người báo cáo</small><p>{reportDetail.description}</p></div>}
                <article className="moderation-review-card">
                  <div className="moderation-review-meta"><strong>{"★".repeat(reportDetail.review.rating)}{"☆".repeat(5 - reportDetail.review.rating)}</strong><small>Đánh giá #{reportDetail.review.review_id}</small></div>
                  <p>{reportDetail.review.comment || "Không có nội dung bình luận."}</p>
                  <small>Người đánh giá: {adminDetail?.reviewer.full_name ?? `#${reportDetail.review.reviewer_id}`} · Người được đánh giá: {adminDetail?.reviewee.full_name ?? `#${reportDetail.review.reviewee_id}`}</small>
                </article>
                {reportDetail.releases.length > 0 && <div className="moderation-audit">
                  <h3>Lịch sử trả báo cáo</h3>
                  {reportDetail.releases.map((release) => <p key={release.release_id}>Trả bởi #{release.actor_user_id} · {release.reason} · {new Date(release.created_at).toLocaleString("vi-VN")}</p>)}
                </div>}
                {adminDetail && <div className="moderation-audit">
                  <h3>Trạng thái hiển thị: {adminDetail.moderation.status === "Hidden" ? "Đã ẩn" : "Đang hiển thị"}</h3>
                  <h3>Báo cáo liên quan</h3>
                  {adminDetail.reports.map((report) => <p key={report.report_id}>#{report.report_id} · {statusLabels[report.status]} · {reasonLabels[report.reason_code] ?? report.reason_code}</p>)}
                  {adminDetail.escalations.length > 0 && <>
                    <h3>Lịch sử chuyển cấp</h3>
                    {adminDetail.escalations.map((item) => <p key={item.escalation_id}>{item.reason || "Không có ghi chú"} · {item.created_at ? new Date(item.created_at).toLocaleString("vi-VN") : "Thời gian không có sẵn"}{item.is_legacy ? " · Dữ liệu cũ" : ""}</p>)}
                  </>}
                  {adminDetail.actions.length > 0 && <>
                    <h3>Lịch sử thao tác quản trị</h3>
                    {adminDetail.actions.map((action) => <p key={action.moderation_action_id}>{action.action_type === "Hide" ? "Đã ẩn" : "Đã khôi phục"} bởi #{action.administrator_id} · {action.reason} · {new Date(action.created_at).toLocaleString("vi-VN")}</p>)}
                  </>}
                  {adminDetail.releases.length > 0 && <>
                    <h3>Lịch sử trả báo cáo</h3>
                    {adminDetail.releases.map((release) => <p key={release.release_id}>Trả bởi #{release.actor_user_id} · {release.reason} · {new Date(release.created_at).toLocaleString("vi-VN")}</p>)}
                  </>}
                </div>}
                {actionError && <p className="form-error" role="alert">{actionError}</p>}
                <div className="moderation-actions">
                  {canClaim && <button type="button" className="dark-button" onClick={() => void claim()} disabled={actionBusy}>Nhận xử lý</button>}
                  {canActOnReport && <>
                    <button type="button" className="outline-button" onClick={() => openAction("release")} disabled={actionBusy}>Trả hàng đợi</button>
                    <button type="button" className="outline-button" onClick={() => openAction("dismiss")} disabled={actionBusy}>Đóng báo cáo</button>
                    <button type="button" className="outline-button" onClick={() => openAction("escalate")} disabled={actionBusy}>Chuyển cấp</button>
                  </>}
                  {isAdmin && adminDetail && reportDetail.moderation.status === "Visible" && <button type="button" className="danger-outline-button" onClick={() => openAction("hide")} disabled={actionBusy}>Ẩn đánh giá</button>}
                  {canRestore && <button type="button" className="outline-button" onClick={() => openAction("restore")} disabled={actionBusy}>Khôi phục đánh giá</button>}
                </div>
                {isAdmin && reportDetail.moderation.status === "Hidden" && hasOpenReports && <p className="muted">Chưa thể khôi phục khi còn báo cáo chưa được giải quyết.</p>}
                {pendingAction && <form className="moderation-action-form" onSubmit={(event) => void submitAction(event)}>
                  <h3>{actionTitle[pendingAction]}</h3>
                  <label htmlFor="moderation-action-reason">{pendingAction === "release"
                    ? <>Lý do trả về hàng đợi <span>(bắt buộc; lưu trong lịch sử kiểm toán)</span></>
                    : <>Lý do <span>(bắt buộc)</span></>}</label>
                  <textarea id="moderation-action-reason" value={actionReason} onChange={(event) => setActionReason(event.target.value.slice(0, 1000))} maxLength={1000} rows={3} required />
                  {pendingAction === "hide" && isUnresolved(reportDetail.status) && <>
                    <label htmlFor="moderation-internal-note">Ghi chú nội bộ <span>(không bắt buộc; lưu cùng báo cáo này)</span></label>
                    <textarea id="moderation-internal-note" value={internalNote} onChange={(event) => setInternalNote(event.target.value.slice(0, 1000))} maxLength={1000} rows={2} />
                  </>}
                  <div className="moderation-action-form-footer">
                    <button type="button" className="outline-button" onClick={() => setPendingAction(null)} disabled={actionBusy}>Hủy</button>
                    <button type="submit" className="dark-button" disabled={actionBusy || !actionReason.trim()}>{actionBusy ? "Đang xử lý…" : "Xác nhận"}</button>
                  </div>
                </form>}
              </div>}
      </section>
    </div>
  </main>;
}
