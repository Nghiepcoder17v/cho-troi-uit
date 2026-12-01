import { useCallback, useEffect, useState } from "react";
import { AppShell, type AppView } from "./components/AppShell";
import { ProductDetailModal } from "./components/ProductDetailModal";
import { CartDrawer } from "./components/CartDrawer";
import { AuthModal } from "./components/AuthModal";
import { AccountView } from "./pages/AccountPage";
import { EmailVerificationPage } from "./pages/EmailVerificationPage";
import { MarketPage } from "./pages/MarketPage";
import { ExplorePage } from "./pages/ExplorePage";
import { PublicProfilePage } from "./pages/PublicProfilePage";
import { SellPage } from "./pages/SellPage";
import { AdminControlsPage } from "./pages/AdminControlsPage";
import { ReviewModerationPage } from "./pages/ReviewModerationPage";
import {
  acceptTransaction,
  addFavorite,
  buyProduct,
  cancelTransaction,
  confirmTransactionCompletion,
  getMe,
  getMyPermissions,
  getMyFavorites,
  getMyProducts,
  getProduct,
  getPurchases,
  getSales,
  updateMyProfile,
  rejectTransaction,
  listCategories,
  listProducts,
  logout,
  removeFavorite,
} from "./api";
import type { AdminRoleCode, Category, Condition, FavoriteItem, OrderAction, Pagination, Product, ProductSort, TransactionHistory, User } from "./types";
import { useTheme } from "./hooks/useTheme";

function App() {
  const [showVerificationPage, setShowVerificationPage] = useState(
    window.location.pathname === "/verify-email",
  );
  const [user, setUser] = useState<User | null>(null);
  const [roleCodes, setRoleCodes] = useState<AdminRoleCode[]>([]);
  const isAdmin = roleCodes.includes("ADMIN");
  const isModerator = isAdmin || roleCodes.includes("MODERATOR");
  const [view, setView] = useState<AppView>("market");
  const [publicProfileUserId, setPublicProfileUserId] = useState<number | null>(null);
  const [publicProfileReturnView, setPublicProfileReturnView] = useState<"market" | "explore" | "account" | "public-profile">("market");
  const { theme, toggleTheme } = useTheme();
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [showAuth, setShowAuth] = useState(false);
  const [authMode, setAuthMode] = useState<"login" | "register">("login");
  const [query, setQuery] = useState("");
  const [submittedQuery, setSubmittedQuery] = useState("");
  const [category, setCategory] = useState<number | undefined>();
  const [filterCondition, setFilterCondition] = useState<Condition | "">("");
  const [minPrice, setMinPrice] = useState("");
  const [maxPrice, setMaxPrice] = useState("");
  const [sort, setSort] = useState<ProductSort>("newest");
  const [appliedCondition, setAppliedCondition] = useState<Condition | undefined>();
  const [appliedMinPrice, setAppliedMinPrice] = useState<number | undefined>();
  const [appliedMaxPrice, setAppliedMaxPrice] = useState<number | undefined>();
  const [appliedSort, setAppliedSort] = useState<ProductSort>("newest");
  const [products, setProducts] = useState<Product[]>([]);
  const [page, setPage] = useState(1);
  const [pagination, setPagination] = useState<Pagination>({ current_page: 1, page_size: 12, total_items: 0, total_pages: 0 });
  const [categories, setCategories] = useState<Category[]>([]);
  const [purchases, setPurchases] = useState<TransactionHistory[]>([]);
  const [sales, setSales] = useState<TransactionHistory[]>([]);
  const [myProducts, setMyProducts] = useState<Product[]>([]);
  const [favorites, setFavorites] = useState<FavoriteItem[]>([]);
  const [favoritesError, setFavoritesError] = useState("");
  const [pendingFavoriteIds, setPendingFavoriteIds] = useState<Set<number>>(() => new Set());
  const [cart, setCart] = useState<Product[]>(() => {
    try { return JSON.parse(localStorage.getItem("cart") ?? "[]") as Product[]; } catch { return []; }
  });
  const [selectedProduct, setSelectedProduct] = useState<Product | null>(null);
  const [showCart, setShowCart] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [loadingProducts, setLoadingProducts] = useState(false);
  const denyModerationAccess = useCallback((message: string) => {
    setView("account");
    setError(message);
  }, []);

  const refreshProducts = async () => {
    setLoadingProducts(true);
    try {
      setError("");
      const result = await listProducts({
        q: submittedQuery,
        category_id: category,
        condition: appliedCondition,
        min_price: appliedMinPrice,
        max_price: appliedMaxPrice,
        sort: appliedSort,
        page,
      });
      setProducts(result.data);
      setPagination(result.pagination ?? { current_page: page, page_size: 12, total_items: result.data.length, total_pages: 1 });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Không thể tải sản phẩm");
    } finally {
      setLoadingProducts(false);
    }
  };

  const refreshFavorites = async () => {
    try {
      const savedItems = await getMyFavorites();
      setFavorites(savedItems);
      setFavoritesError("");
      return savedItems;
    } catch (reason) {
      setFavoritesError(reason instanceof Error ? reason.message : "Không thể tải danh sách đã lưu.");
      throw reason;
    }
  };

  useEffect(() => {
    void listCategories()
      .then((loadedCategories) => setCategories(loadedCategories))
      .catch((reason) => setError(reason instanceof Error ? reason.message : "Không thể tải dữ liệu"));
    try {
      // Remove the bearer token left by older versions of the app.
      localStorage.removeItem("access_token");
    } catch {
      // Cookie authentication still works when browser storage is unavailable.
    }
    void getMe().then(async (nextUser) => {
      setUser(nextUser);
      try {
        setRoleCodes((await getMyPermissions()).role_codes);
      } catch {
        setRoleCodes([]);
      }
      void refreshFavorites().catch(() => undefined);
    }).catch(() => {
      setUser(null);
      setRoleCodes([]);
      setFavorites([]);
      setFavoritesError("");
    });
  }, []);

  useEffect(() => {
    if (view === "explore") void refreshProducts();
    if (view === "account" && user) {
      void Promise.all([getMyProducts(), getPurchases(), getSales()]).then(([mine, bought, sold]) => {
        setMyProducts(mine);
        setPurchases(bought);
        setSales(sold);
      }).catch((reason) => setError(reason instanceof Error ? reason.message : "Không thể tải tài khoản"));
      void refreshFavorites().catch(() => undefined);
    }
  }, [view, user, category, page, submittedQuery, appliedCondition, appliedMinPrice, appliedMaxPrice, appliedSort]);

  useEffect(() => {
    if (view !== "admin" || !user) return;
    let active = true;
    void getMyPermissions().then((permissions) => {
      if (!active) return;
      setRoleCodes(permissions.role_codes);
      if (!permissions.role_codes.includes("ADMIN")) {
        denyModerationAccess("Bạn không có quyền truy cập khu vực quản trị.");
      }
    }).catch(() => {
      if (!active) return;
      setRoleCodes([]);
      denyModerationAccess("Không thể xác minh quyền truy cập. Vui lòng đăng nhập lại.");
    });
    return () => { active = false; };
  }, [view, user, denyModerationAccess]);

  const searchProducts = () => {
    const nextQuery = query.trim();
    if (view === "explore" && page === 1 && submittedQuery === nextQuery) void refreshProducts();
    setSubmittedQuery(nextQuery);
    setPage(1);
    setView("explore");
  };

  const exploreCategory = (categoryId?: number) => {
    setCategory(categoryId);
    setPage(1);
    setView("explore");
  };

  const applyExploreFilters = () => {
    const parsePrice = (value: string, label: string): number | undefined | null => {
      const normalized = value.trim();
      if (!normalized) return undefined;
      if (!/^\d+(?:\.\d{1,2})?$/.test(normalized)) {
        setError(`${label} phải có tối đa 2 chữ số thập phân.`);
        return null;
      }
      const parsed = Number(normalized);
      if (!Number.isFinite(parsed) || parsed < 0 || parsed > 99999999.99) {
        setError(`${label} phải nằm trong khoảng 0 đến 99.999.999,99.`);
        return null;
      }
      return parsed;
    };
    const minimum = parsePrice(minPrice, "Giá tối thiểu");
    if (minimum === null) return;
    const maximum = parsePrice(maxPrice, "Giá tối đa");
    if (maximum === null) return;
    if (minimum !== undefined && maximum !== undefined && minimum > maximum) {
      setError("Giá tối thiểu không được lớn hơn giá tối đa.");
      return;
    }
    setAppliedCondition(filterCondition || undefined);
    setAppliedMinPrice(minimum);
    setAppliedMaxPrice(maximum);
    setAppliedSort(sort);
    setPage(1);
    setView("explore");
    setError("");
  };

  const clearExploreFilters = () => {
    setQuery("");
    setSubmittedQuery("");
    setCategory(undefined);
    setFilterCondition("");
    setMinPrice("");
    setMaxPrice("");
    setSort("newest");
    setAppliedCondition(undefined);
    setAppliedMinPrice(undefined);
    setAppliedMaxPrice(undefined);
    setAppliedSort("newest");
    setPage(1);
    if (
      view === "explore" && page === 1 && submittedQuery === "" && category === undefined
      && appliedCondition === undefined && appliedMinPrice === undefined
      && appliedMaxPrice === undefined && appliedSort === "newest"
    ) void refreshProducts();
  };

  const refreshAccount = async () => {
    const [mine, bought, sold] = await Promise.all([getMyProducts(), getPurchases(), getSales()]);
    setMyProducts(mine);
    setPurchases(bought);
    setSales(sold);
    await refreshFavorites().catch(() => undefined);
  };

  const toggleFavorite = async (productId: number) => {
    if (!user) {
      setAuthMode("login");
      setShowAuth(true);
      return;
    }
    if (pendingFavoriteIds.has(productId)) return;
    const isSaved = favorites.some((item) => item.product_id === productId);
    setPendingFavoriteIds((current) => new Set(current).add(productId));
    try {
      if (isSaved) await removeFavorite(productId);
      else await addFavorite(productId);
      await refreshFavorites();
      setNotice(isSaved ? "Đã bỏ sản phẩm khỏi danh sách đã lưu." : "Đã lưu sản phẩm.");
      setError("");
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : "Không thể cập nhật danh sách đã lưu.";
      setFavoritesError(message);
      setError(message);
    } finally {
      setPendingFavoriteIds((current) => {
        const next = new Set(current);
        next.delete(productId);
        return next;
      });
    }
  };

  const openFavoriteProduct = async (productId: number) => {
    try {
      setSelectedProduct(await getProduct(productId));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Không thể mở sản phẩm đã lưu.");
    }
  };

  const handleOrderAction = async (transactionId: number, action: OrderAction) => {
    try {
      const actions: Record<OrderAction, (id: number) => Promise<void>> = {
        accept: acceptTransaction,
        reject: rejectTransaction,
        cancel: cancelTransaction,
        "confirm-completion": confirmTransactionCompletion,
      };
      await actions[action](transactionId);
      await refreshAccount();
      await refreshProducts();
      const messages: Record<OrderAction, string> = {
        accept: "Đã chấp nhận yêu cầu mua.",
        reject: "Đã từ chối yêu cầu và mở bán lại sản phẩm.",
        cancel: "Đã hủy giao dịch và giải phóng sản phẩm.",
        "confirm-completion": "Đã ghi nhận xác nhận hoàn tất.",
      };
      setNotice(messages[action]);
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Không thể cập nhật giao dịch");
    }
  };

  const signOut = async () => {
    let logoutFailed = false;
    try {
      await logout();
    } catch {
      logoutFailed = true;
    }
    localStorage.removeItem("cart");
    setCart([]);
    setFavorites([]);
    setFavoritesError("");
    setPendingFavoriteIds(new Set());
    setUser(null);
    setRoleCodes([]);
    setView("market");
    setPublicProfileUserId(null);
    setShowCart(false);
    setError(logoutFailed ? "Không thể xác nhận đăng xuất với máy chủ. Hãy thử lại." : "");
  };

  const handleSessionRevoked = (message: string) => {
    localStorage.removeItem("cart");
    setCart([]);
    setFavorites([]);
    setFavoritesError("");
    setPendingFavoriteIds(new Set());
    setPurchases([]);
    setSales([]);
    setMyProducts([]);
    setUser(null);
    setRoleCodes([]);
    setView("market");
    setPublicProfileUserId(null);
    setShowCart(false);
    setSelectedProduct(null);
    setAuthMode("login");
    setShowAuth(true);
    setError("");
    setNotice(message);
  };

  const navigate = (nextView: AppView) => {
    if (nextView === "admin" && (!user || !isAdmin)) {
      setView("account");
      return;
    }
    if (nextView === "moderation" && (!user || !isModerator)) {
      setView("account");
      return;
    }
    setView(nextView);
  };

  const openPublicProfile = (userId: number) => {
    const returnView = view === "public-profile"
      ? publicProfileReturnView
      : view === "account" ? "account" : view === "explore" ? "explore" : "market";
    setPublicProfileReturnView(returnView);
    setPublicProfileUserId(userId);
    setSelectedProduct(null);
    setView("public-profile");
  };

  const saveMyProfile = async (body: { full_name?: string; major?: string | null }) => {
    const updated = await updateMyProfile(body);
    setUser(updated);
    setNotice("Hồ sơ cá nhân đã được cập nhật.");
    setError("");
    return updated;
  };

  const handleProductUpdated = async () => {
    await refreshAccount();
    setNotice("Tin đăng đã được cập nhật.");
    setError("");
  };

  const addToCart = (product: Product) => {
    if (!user) {
      setAuthMode("login");
      setShowAuth(true);
      return;
    }
    if (!cart.some((item) => item.product_id === product.product_id)) {
      const next = [...cart, product];
      setCart(next);
      localStorage.setItem("cart", JSON.stringify(next));
      setNotice("Đã thêm sản phẩm vào giỏ hàng.");
    }
  };

  const removeFromCart = (productId: number) => {
    const next = cart.filter((item) => item.product_id !== productId);
    setCart(next);
    localStorage.setItem("cart", JSON.stringify(next));
  };

  const checkout = async () => {
    if (!cart.length) return;
    const submittedIds: number[] = [];
    const failures: string[] = [];

    for (const cachedProduct of cart) {
      try {
        const latestProduct = await getProduct(cachedProduct.product_id);
        if (latestProduct.status !== "Available") {
          throw new Error("Sản phẩm không còn khả dụng");
        }
        // Luôn dùng giá/trạng thái vừa đọc từ API, không tin dữ liệu cache localStorage.
        await buyProduct(latestProduct.product_id, latestProduct.price);
        submittedIds.push(latestProduct.product_id);
      } catch (reason) {
        const message = reason instanceof Error ? reason.message : "Không thể gửi yêu cầu";
        failures.push(`${cachedProduct.title}: ${message}`);
      }
    }

    const remaining = cart.filter((item) => !submittedIds.includes(item.product_id));
    setCart(remaining);
    if (remaining.length) localStorage.setItem("cart", JSON.stringify(remaining));
    else localStorage.removeItem("cart");
    setShowCart(false);

    if (submittedIds.length) {
      setNotice(`${submittedIds.length} yêu cầu mua đã được gửi. Sản phẩm đang được giữ chỗ chờ người bán phản hồi.`);
    }
    await refreshProducts();
    if (user) {
      try {
        await refreshAccount();
      } catch (reason) {
        failures.push(reason instanceof Error ? `Không thể làm mới dữ liệu tài khoản: ${reason.message}` : "Không thể làm mới dữ liệu tài khoản");
      }
    }
    if (failures.length) setError(`Một số sản phẩm chưa gửi được yêu cầu:\n${failures.join("\n")}`);
  };

  const favoriteIds = new Set(favorites.map((item) => item.product_id));

  return showVerificationPage
    ? <EmailVerificationPage onLogin={() => {
      window.history.replaceState(null, "", "/");
      setShowVerificationPage(false);
      setAuthMode("login");
      setShowAuth(true);
    }} />
    : (
    <AppShell
      user={user}
      isModerator={isModerator}
      isAdmin={isAdmin}
      view={view}
      mobileNavOpen={mobileNavOpen}
      cartCount={cart.length}
      notice={notice}
      error={error}
      onNavigate={navigate}
      onOpenLogin={() => { setAuthMode("login"); setShowAuth(true); }}
      onOpenCart={() => { setShowCart(true); setMobileNavOpen(false); }}
      onToggleMenu={() => setMobileNavOpen((open) => !open)}
      onCloseMenu={() => setMobileNavOpen(false)}
      onClearNotice={() => setNotice("")}
      onClearError={() => setError("")}
    >
      {view === "market" && <MarketPage
        categories={categories}
        query={query}
        onQueryChange={setQuery}
        onSearch={searchProducts}
        onExplore={exploreCategory}
      />}
      {view === "explore" && <ExplorePage
        categories={categories}
        products={products}
        page={page}
        pagination={pagination}
        query={query}
        categoryId={category}
        condition={filterCondition}
        minPrice={minPrice}
        maxPrice={maxPrice}
        sort={sort}
        hasActiveFilters={Boolean(
          query || submittedQuery || category !== undefined || filterCondition || minPrice || maxPrice
          || sort !== "newest" || appliedCondition !== undefined
          || appliedMinPrice !== undefined || appliedMaxPrice !== undefined || appliedSort !== "newest"
        )}
        loading={loadingProducts}
        favoriteIds={favoriteIds}
        pendingFavoriteIds={pendingFavoriteIds}
        onToggleFavorite={(productId) => void toggleFavorite(productId)}
        onQueryChange={setQuery}
        onSearch={searchProducts}
        onCategoryChange={exploreCategory}
        onConditionChange={setFilterCondition}
        onMinPriceChange={setMinPrice}
        onMaxPriceChange={setMaxPrice}
        onSortChange={setSort}
        onApplyFilters={applyExploreFilters}
        onClearFilters={clearExploreFilters}
        onPageChange={setPage}
        onViewProduct={setSelectedProduct}
      />}
      {view === "sell" && <SellPage user={user} categories={categories} onLogin={() => { setAuthMode("login"); setShowAuth(true); }} onCreated={() => { setView("market"); void refreshProducts(); setNotice("Tin đăng của bạn đã được tạo."); }} />}
      {view === "account" && user && <AccountView
        user={user}
        products={myProducts}
        purchases={purchases}
        sales={sales}
        cart={cart}
        favorites={favorites}
        favoritesError={favoritesError}
        pendingFavoriteIds={pendingFavoriteIds}
        theme={theme}
        onToggleTheme={toggleTheme}
        onSignOut={signOut}
        onAction={(id, action) => void handleOrderAction(id, action)}
        onReviewSaved={refreshAccount}
        onRemoveCart={removeFromCart}
        onCheckout={() => void checkout()}
        onProfileUpdated={saveMyProfile}
        onProductUpdated={handleProductUpdated}
        onOpenPublicProfile={openPublicProfile}
        onRemoveFavorite={(productId) => void toggleFavorite(productId)}
        onViewFavorite={(productId) => void openFavoriteProduct(productId)}
        onBrowseMarketplace={() => setView("explore")}
        onRefreshFavorites={() => void refreshFavorites().catch(() => undefined)}
        onSessionRevoked={handleSessionRevoked}
      />}
      {view === "account" && !user && <div className="empty-state account-empty">Đăng nhập để xem tài khoản của bạn.</div>}
      {view === "moderation" && user && isModerator && <ReviewModerationPage
        currentUserId={user.user_id}
        onAccessDenied={denyModerationAccess}
      />}
      {view === "moderation" && (!user || !isModerator) && <div className="empty-state account-empty">Bạn không có quyền truy cập khu vực kiểm duyệt.</div>}
      {view === "admin" && user && isAdmin && <AdminControlsPage currentUserId={user.user_id} />}
      {view === "admin" && (!user || !isAdmin) && <div className="empty-state account-empty">Bạn không có quyền truy cập khu vực quản trị.</div>}
      {view === "public-profile" && publicProfileUserId !== null && <PublicProfilePage
        userId={publicProfileUserId}
        currentUserId={user?.user_id ?? null}
        favoriteIds={favoriteIds}
        pendingFavoriteIds={pendingFavoriteIds}
        onToggleFavorite={(productId) => void toggleFavorite(productId)}
        onBack={() => setView(publicProfileReturnView)}
        onViewProduct={setSelectedProduct}
      />}
      {selectedProduct && <ProductDetailModal
        product={selectedProduct}
        currentUserId={user?.user_id ?? null}
        isFavorite={favoriteIds.has(selectedProduct.product_id)}
        favoriteBusy={pendingFavoriteIds.has(selectedProduct.product_id)}
        onToggleFavorite={() => void toggleFavorite(selectedProduct.product_id)}
        onClose={() => setSelectedProduct(null)}
        onAdd={() => { addToCart(selectedProduct); setSelectedProduct(null); }}
        onViewSeller={() => openPublicProfile(selectedProduct.seller.user_id)}
      />}
      {showCart && <CartDrawer cart={cart} onClose={() => setShowCart(false)} onRemove={removeFromCart} onCheckout={() => void checkout()} />}
      {showAuth && <AuthModal mode={authMode} onClose={() => setShowAuth(false)} onModeChange={setAuthMode} onAuthenticated={(nextUser) => {
        setUser(nextUser);
        setRoleCodes([]);
        void getMyPermissions().then((permissions) => setRoleCodes(permissions.role_codes)).catch(() => setRoleCodes([]));
        setShowAuth(false);
        void refreshFavorites().catch(() => undefined);
      }} />}
    </AppShell>
  );
}

export default App;
