<script setup lang="ts">
// 标注（学生）：一题一屏，两个写法并排，三个大按钮；做完自动下一题。标注只是评估样本，不改任何对象。
import { onMounted, ref } from "vue";
import EvidenceBlock from "../components/EvidenceBlock.vue";
import { getNextLabel, postLabel, type LabelAnswer, type LabelItem } from "../api";

const item = ref<LabelItem | null>(null);
const note = ref("");
const assignedN = ref(0);
const doneN = ref(0);
const loading = ref(true);
const busy = ref(false);
const error = ref("");
const shownAt = ref(Date.now()); // 这一题出现的时刻，答的时候算用时

async function next() {
  loading.value = true;
  error.value = "";
  try {
    const got = await getNextLabel();
    item.value = got;
    assignedN.value = got.assigned ?? assignedN.value;
    doneN.value = got.done ?? doneN.value;
    note.value = "";
    shownAt.value = Date.now();
  } catch (e) {
    error.value = e instanceof Error ? e.message : "加载失败";
  } finally {
    loading.value = false;
  }
}

async function answer(a: LabelAnswer) {
  if (!item.value?.item_id || busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    const r = await postLabel(item.value.item_id, a, note.value.trim(), Math.max(0, Math.round((Date.now() - shownAt.value) / 1000)));
    await next();
  } catch (e) {
    error.value = e instanceof Error ? e.message : "没有记下，请再点一次";
  } finally {
    busy.value = false;
  }
}

onMounted(next);
</script>

<template>
  <div v-loading="loading" class="label-page">
    <h2>标注：这两个写法是不是同一个东西</h2>
    <p class="muted">分给你 {{ assignedN }} 条，已判 {{ doneN }} 条。拿不准就选"拿不准"，不用猜；你的答案只用来检验雷达，不会改任何对象。</p>
    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" style="margin-bottom: 12px" />

    <template v-if="item?.item_id">
      <div class="pair">
        <el-card shadow="never" class="side">
          <div class="name">{{ item.a?.name }}</div>
          <div v-if="item.a?.kind" class="muted">{{ item.a.kind }}</div>
        </el-card>
        <div class="vs">？</div>
        <el-card shadow="never" class="side">
          <div class="name">{{ item.b?.name }}</div>
          <div v-if="item.b?.kind" class="muted">{{ item.b.kind }}</div>
        </el-card>
      </div>
      <EvidenceBlock :sides="item.evidence ?? null" />
      <div class="buttons">
        <el-button type="primary" size="large" class="big" :disabled="busy" @click="answer('same')">是同一个</el-button>
        <el-button size="large" class="big" :disabled="busy" @click="answer('different')">不是同一个</el-button>
        <el-button size="large" class="big" :disabled="busy" @click="answer('unsure')">拿不准</el-button>
        <el-button size="large" class="big" :disabled="busy" @click="answer('not_drug')">这不是药名</el-button>
      </div>
      <el-input v-model="note" type="textarea" :rows="2" maxlength="300" placeholder="备注（可不填）" style="max-width: 640px" />
    </template>
    <el-empty v-else-if="!loading && !error" description="现在没有要标的题了，过一阵再来看看" />
  </div>
</template>

<style scoped>
.pair {
  display: flex;
  align-items: stretch;
  gap: 16px;
  margin: 20px 0;
}
.side {
  flex: 1;
  min-height: 120px;
  display: flex;
  align-items: center;
  justify-content: center;
  text-align: center;
}
.name {
  font-size: 22px;
  font-weight: 600;
  color: #113e36;
  word-break: break-word;
}
.vs {
  align-self: center;
  font-size: 28px;
  color: #1b6958;
}
.buttons {
  display: flex;
  gap: 16px;
  margin-bottom: 16px;
}
.big {
  flex: 1;
  max-width: 180px;
  height: 64px;
  font-size: 18px;
}
</style>
