export type ProductStatus = "Available" | "Reserved" | "Sold" | "Hidden";
export type TransactionStatus = "Pending" | "Accepted" | "Completed" | "Cancelled";
export type OrderAction = "accept" | "reject" | "cancel" | "confirm-completion";
export type Condition = "Brand New" | "Like New" | "Good" | "Fair";
export type ProductSort = "newest" | "price_asc" | "price_desc";

export interface Seller {
  user_id: number;
  full_name: string;
}

export interface SellerReputation {
  user_id: number;
  score: number | null;
  review_count: number;
  rating_distribution: Record<"1" | "2" | "3" | "4" | "5", number>;
  completed_sales: number;
  total_sales: number;
  label: string;
}

export interface ReviewMine {
  review_id: number;
  rating: number;
  comment: string | null;
  created_at: string;
  updated_at: string;
}

export interface Review extends ReviewMine {
  transaction_id: number;
  reviewer_id: number;
  reviewee_id: number;
  reviewer: Seller;
  direction: "received" | "sent";
  counterparty: Seller;
  product_title: string;
}

export type ReviewReportStatus =
  | "Submitted"
  | "InReview"
  | "Escalated"
  | "Dismissed"
  | "Actioned";

export interface ReviewReportCreate {
  reason_code: string;
  description?: string | null;
}

export interface ReviewReport {
  report_id: number;
  review_id: number;
  reason_code: string;
  description: string | null;
  status: ReviewReportStatus;
  submitted_at: string;
  updated_at: string;
  resolved_at: string | null;
  resolution_code: string | null;
}

export interface ReviewModerationQueueItem {
  report_id: number;
  review_id: number;
  reason_code: string;
  description: string | null;
  status: ReviewReportStatus;
  submitted_at: string;
  updated_at: string;
  assigned_moderator_user_id: number | null;
  assigned_moderator_name: string | null;
  review_started_at: string | null;
  resolved_at: string | null;
  resolution_code: string | null;
}

export interface ReviewModerationAction {
  moderation_action_id: number;
  report_id: number | null;
  administrator_id: number;
  action_type: "Hide" | "Restore";
  reason: string;
  created_at: string;
}

export interface ReviewEscalation {
  escalation_id: number;
  report_id: number;
  actor_user_id: number | null;
  reason: string | null;
  created_at: string | null;
  is_legacy: boolean;
}

export interface ReviewRelease {
  release_id: number;
  report_id: number;
  actor_user_id: number;
  reason: string;
  created_at: string;
}

export interface ReviewModerationReportDetail extends ReviewModerationQueueItem {
  review: {
    review_id: number;
    transaction_id: number;
    reviewer_id: number;
    reviewee_id: number;
    rating: number;
    comment: string | null;
    created_at: string;
    updated_at: string;
  };
  transaction: {
    transaction_id: number;
    product_id: number;
    buyer_id: number;
    status: TransactionStatus;
    amount: number;
  };
  moderation: { status: "Visible" | "Hidden" };
  actions: ReviewModerationAction[];
  releases: ReviewRelease[];
}

export interface ReviewModerationDetail {
  review: ReviewModerationReportDetail["review"];
  reviewer: Seller;
  reviewee: Seller;
  transaction: ReviewModerationReportDetail["transaction"];
  moderation: { status: "Visible" | "Hidden" };
  reports: ReviewModerationQueueItem[];
  actions: ReviewModerationAction[];
  escalations: ReviewEscalation[];
  releases: ReviewRelease[];
}

export interface ReviewReportEnvelope {
  status: string;
  message: string;
  data: ReviewReport;
}

export interface ReviewReportListEnvelope {
  status: string;
  data: ReviewReport[];
}

export interface ReviewModerationQueueEnvelope {
  status: string;
  data: ReviewModerationQueueItem[];
  pagination: Pagination;
}

export interface ReviewModerationReportEnvelope {
  status: string;
  message: string;
  data: ReviewModerationReportDetail;
}

export interface ReviewModerationDetailEnvelope {
  status: string;
  data: ReviewModerationDetail;
}

export interface ReviewModerationMessageEnvelope {
  status: string;
  message: string;
}

export interface ProductMedia {
  media_id: number;
  url: string;
  content_type: string;
  size_bytes: number;
  width: number;
  height: number;
  sort_order: number;
  is_cover: boolean;
  alt_text: string | null;
}

export interface FavoriteProduct {
  product_id: number;
  title: string;
  price: number;
  condition: Condition;
  status: ProductStatus;
  seller: Seller;
}

export interface FavoriteItem {
  product_id: number;
  created_at: string;
  status: ProductStatus;
  product: FavoriteProduct | null;
}

export interface Product {
  product_id: number;
  category_id: number;
  title: string;
  description: string | null;
  price: number;
  condition: Condition;
  status: ProductStatus;
  created_at: string;
  seller: Seller;
  media?: ProductMedia[];
}

export interface Category {
  category_id: number;
  category_name: string;
}

export interface Pagination {
  current_page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
}

export type TransactionEventType =
  | "REQUEST_CREATED"
  | "SELLER_ACCEPTED"
  | "SELLER_REJECTED"
  | "BUYER_CANCELLED"
  | "SELLER_CANCELLED"
  | "BUYER_CONFIRMED"
  | "SELLER_CONFIRMED"
  | "TRANSACTION_COMPLETED";

export interface TransactionEvent {
  event_id: number;
  event_type: TransactionEventType;
  from_status: TransactionStatus | null;
  to_status: TransactionStatus;
  occurred_at: string;
  actor: Seller | null;
}

export interface TransactionHistory {
  transaction_id: number;
  product_id: number;
  amount: number;
  status: TransactionStatus;
  transaction_date: string;
  buyer_confirmed_at: string | null;
  seller_confirmed_at: string | null;
  product_title: string;
  buyer: Seller;
  seller: Seller | null;
  my_review: ReviewMine | null;
  events: TransactionEvent[];
}

export interface User {
  user_id: number;
  student_id: string;
  email: string;
  email_verified: boolean;
  full_name: string;
  major: string | null;
  created_at: string;
}


export interface PublicProfile {
  user_id: number;
  full_name: string;
  major: string | null;
  created_at: string;
  score: number | null;
  review_count: number;
  completed_sales: number;
  label: string;
}

export type AdminRoleCode = "MODERATOR" | "ADMIN";

export interface MyPermissions {
  role_codes: AdminRoleCode[];
}

export interface AdminUserSummary {
  user_id: number;
  student_id: string;
  email: string;
  full_name: string;
  created_at: string;
}

export interface AdminRoleAssignment {
  assignment_id: number;
  user: AdminUserSummary;
  role_code: AdminRoleCode;
  granted_at: string;
  granted_by_user_id: number | null;
  granted_by_name: string | null;
  grant_reason: string;
  revoked_at: string | null;
  revoked_by_user_id: number | null;
  revoked_by_name: string | null;
  revoke_reason: string | null;
}

export interface AdminRoleAssignmentEvent {
  event_id: number;
  assignment_id: number;
  target_user: AdminUserSummary;
  role_code: AdminRoleCode;
  actor_user_id: number;
  actor_name: string;
  actor_role_code: AdminRoleCode;
  event_code: "GRANTED" | "REVOKED";
  reason: string;
  occurred_at: string;
}

export interface ProductUpdatePayload {
  category_id?: number;
  title?: string;
  description?: string | null;
  price?: number;
  condition?: Condition;
  status?: "Available" | "Hidden";
}
