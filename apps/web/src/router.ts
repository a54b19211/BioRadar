import { createRouter, createWebHistory } from "vue-router";
import { auth, canSee, checkSession } from "./api";
import { PUBLIC, publicPath } from "./public";

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/login", component: () => import("./pages/LoginPage.vue") },
    { path: "/register", component: () => import("./pages/RegisterPage.vue") },
    { path: "/", component: () => import("./pages/OverviewPage.vue") },
    { path: "/ask", component: () => import("./pages/AskPage.vue") },
    {
      path: "/analyses/:id",
      component: () => import("./pages/AnalysisPage.vue"),
    },
    { path: "/topics", component: () => import("./pages/TopicsPage.vue") },
    { path: "/topics/:id", component: () => import("./pages/TopicPage.vue") },
    { path: "/monitor", component: () => import("./pages/MonitorPage.vue") },
    { path: "/brief", component: () => import("./pages/BriefPage.vue") },
    { path: "/brief/:week", component: () => import("./pages/BriefPage.vue") },
    { path: "/calendar", component: () => import("./pages/CalendarPage.vue") },
    { path: "/object", component: () => import("./pages/ObjectSearchPage.vue") },
    { path: "/object/:ref", component: () => import("./pages/ObjectPage.vue") },
    { path: "/judgments", component: () => import("./pages/JudgmentsPage.vue") },
    { path: "/label", component: () => import("./pages/LabelPage.vue") },
    { path: "/review", component: () => import("./pages/ReviewPage.vue") },
    { path: "/change-password", component: () => import("./pages/ChangePasswordPage.vue") },
    { path: "/inventory", component: () => import("./pages/InventoryPage.vue") },
    { path: "/inventory/:id", component: () => import("./pages/InventoryPage.vue") },
    { path: "/:rest(.*)*", redirect: "/" },
  ],
});

router.beforeEach(async (to) => {
  // Public build: only the pages that can be talked through; the rest are not reachable even by address.
  if (PUBLIC && !publicPath(to.path)) return "/";
  if (to.path === "/login" || to.path === "/register") return true;
  if (auth.signedIn === null) await checkSession().catch(() => {}); // backend down: show the login page
  if (!auth.signedIn) return "/login";
  // 首次登录：改完密码才能去别的页面
  if (auth.mustChange) return to.path === "/change-password" ? true : "/change-password";
  return canSee(to.path) ? true : "/";
});

export default router;
