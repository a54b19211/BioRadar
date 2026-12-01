<script setup lang="ts">
import { ref } from "vue";
import { useRouter } from "vue-router";
import { login } from "../api";
import { PUBLIC } from "../public";
import AuthFrame from "../components/AuthFrame.vue";

const router = useRouter();
const name = ref("");
const credential = ref("");
const busy = ref(false);

async function submit() {
  busy.value = true;
  try {
    await login(name.value.trim(), credential.value);
    router.push("/");
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <AuthFrame>
    <h2>BioRadar 登录</h2>
    <el-form label-position="top" @submit.prevent="submit">
      <el-form-item label="用户名">
        <el-input v-model="name" autofocus />
      </el-form-item>
      <el-form-item label="密码">
        <el-input v-model="credential" type="password" show-password />
      </el-form-item>
      <el-button type="primary" native-type="submit" :loading="busy" :disabled="!name.trim() || !credential"
        >登录</el-button
      >
      <RouterLink v-if="PUBLIC" to="/register" style="margin-left: 16px">没有账号，去注册</RouterLink>
    </el-form>
  </AuthFrame>
</template>
