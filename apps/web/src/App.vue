<script setup lang="ts">
import { useRouter } from "vue-router";
import { auth, canSee, logout } from "./api";
import { label } from "./labels";
import { computed } from "vue";
import { PUBLIC } from "./public";

const router = useRouter();

// `pub`: still shown in the public build (VITE_PUBLIC=1). Every other page stays in the code but is hidden
// from the navigation there and blocked by the router.
const nav = [
  { to: "/", text: "业务全景", pub: true },
  { to: "/ask", text: "提问与调查", pub: false },
  { to: "/topics", text: "专题", pub: false },
  { to: "/monitor", text: "监测", pub: false },
  { to: "/brief", text: "周简报", pub: true },
  { to: "/inventory", text: "数据家底", pub: true },
  { to: "/object", text: "查对象", pub: true },
  { to: "/calendar", text: "日历", pub: true },
  { to: "/judgments", text: "等人核", pub: true }, // 公网审核: shown by role (student, teacher, admin); viewers never see it
  { to: "/label", text: "标注", pub: true },
  { to: "/review", text: "审核台", pub: true },
];
const shown = computed(() => nav.filter((n) => (!PUBLIC || n.pub) && canSee(n.to)));

async function signOut() {
  await logout();
  router.push("/login");
}
</script>

<template>
  <header v-if="auth.signedIn">
    <strong class="brand">BioRadar</strong>
    <nav>
      <RouterLink v-for="n in shown" :key="n.to" :to="n.to">{{ n.text }}</RouterLink>
    </nav>
    <span class="muted">{{ auth.name }}（{{ label("role", auth.role) }}）</span>
    <RouterLink v-if="!auth.mustChange" to="/change-password" class="muted">改密码</RouterLink>
    <el-button size="small" @click="signOut">退出登录</el-button>
  </header>
  <main>
    <RouterView />
  </main>
</template>
