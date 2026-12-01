<script setup lang="ts">
import { ref } from "vue";
import { useRouter } from "vue-router";
import { register } from "../api";
import AuthFrame from "../components/AuthFrame.vue";

const router = useRouter();
const name = ref("");
const credential = ref("");
const invite = ref("");
const busy = ref(false);

async function submit() {
  busy.value = true;
  try {
    await register(name.value.trim(), credential.value, invite.value);
    router.push("/");
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <AuthFrame>
    <h2>BioRadar 注册</h2>
    <el-form label-position="top" @submit.prevent="submit">
      <el-form-item label="用户名">
        <el-input v-model="name" autofocus />
      </el-form-item>
      <el-form-item label="密码（至少 8 位）">
        <el-input v-model="credential" type="password" show-password />
      </el-form-item>
      <el-form-item label="邀请码">
        <el-input v-model="invite" />
      </el-form-item>
      <p class="muted">这个页面没有加密传输，请不要用你在别处用的密码。</p>
      <el-button
        type="primary"
        native-type="submit"
        :loading="busy"
        :disabled="!name.trim() || credential.length < 8 || !invite"
        >注册</el-button
      >
      <RouterLink to="/login" style="margin-left: 16px">已有账号，去登录</RouterLink>
    </el-form>
  </AuthFrame>
</template>
