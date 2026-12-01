<script setup lang="ts">
// 改密码：首次登录被强制跳到这里，改完才能用别的页面。
import { ref } from "vue";
import { useRouter } from "vue-router";
import { auth, changePassword } from "../api";
import AuthFrame from "../components/AuthFrame.vue";

const router = useRouter();
const oldPw = ref("");
const newPw = ref("");
const again = ref("");
const busy = ref(false);
const error = ref("");

async function submit() {
  error.value = "";
  if (newPw.value !== again.value) return void (error.value = "两次输入的新密码不一样");
  busy.value = true;
  try {
    await changePassword(oldPw.value, newPw.value);
    router.push("/");
  } catch (e) {
    error.value = e instanceof Error ? e.message : "没有改成功";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <AuthFrame>
    <h2>修改密码</h2>
    <p v-if="auth.mustChange" class="muted">第一次登录，请先改成自己的密码。</p>
    <el-form label-position="top" @submit.prevent="submit">
      <el-form-item label="现在的密码"><el-input v-model="oldPw" type="password" show-password /></el-form-item>
      <el-form-item label="新密码"><el-input v-model="newPw" type="password" show-password /></el-form-item>
      <el-form-item label="再输一遍新密码"><el-input v-model="again" type="password" show-password /></el-form-item>
      <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" style="margin-bottom: 12px" />
      <el-button type="primary" native-type="submit" :loading="busy" :disabled="!oldPw || !newPw || !again">确定</el-button>
    </el-form>
  </AuthFrame>
</template>
