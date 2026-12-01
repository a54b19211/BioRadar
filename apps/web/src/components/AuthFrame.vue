<script setup lang="ts">
// The frame of the sign-in and sign-up pages: the radar's deep green, the product name on top, the form in a card.
</script>

<template>
  <div class="auth">
    <div class="title">BioRadar　医药行业情报雷达</div>
    <el-card class="card" shadow="never">
      <slot />
    </el-card>
  </div>
</template>

<style scoped>
.auth {
  position: fixed;
  inset: 0;
  overflow: auto;
  background: #113e36;
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 72px 16px 32px;
  box-sizing: border-box;
}
.title {
  color: #fff;
  font-size: 26px;
  font-weight: 600;
  letter-spacing: 1px;
  margin-bottom: 28px;
  text-align: center;
}
.card {
  width: 100%;
  max-width: 380px;
  border: none;
  border-radius: 8px;
}
.card :deep(h2) {
  margin: 0 0 16px;
  color: #113e36;
}
.card :deep(a) {
  color: #1b6958;
}
</style>
