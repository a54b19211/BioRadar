<script setup lang="ts">
// 一次判断的对话框（M60）：等人核清单和对象页都用它。备注必填；写成功后发 done，页面刷新清单。
import { computed, ref, watch } from "vue";
import { postJudgment, revokeJudgment, type PendingRow, type JudgmentResult } from "../api";

const props = defineProps<{ row: PendingRow | null; action: string; revokeId?: number | null }>();
const emit = defineEmits<{ (e: "done", r: JudgmentResult): void; (e: "close"): void }>();

const note = ref("");
const country = ref("CN");
const keep = ref("");
const busy = ref(false);
const error = ref("");

const open = computed(() => !!props.row || !!props.revokeId);
watch(open, (v) => {
  if (v) {
    note.value = "";
    error.value = "";
    keep.value = props.row?.object.id ?? "";
    country.value = props.action === "country_other" ? "" : "CN";
  }
});

const title = computed(
  () =>
    ({
      country_cn: "确认是中国企业",
      country_other: "确认不是中国企业（改成别的国家）",
      same: "确认是同一个",
      different: "确认不是同一个",
      subsidiary: "确认是子公司",
      revoke: "撤销这次判断",
    })[props.revokeId ? "revoke" : props.action] ?? "判断",
);

async function submit() {
  if (!note.value.trim()) {
    error.value = "备注必填：写一句为什么这样判";
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const r = props.row;
    let out: JudgmentResult;
    if (props.revokeId) out = await revokeJudgment(props.revokeId, note.value.trim());
    else if (props.action.startsWith("country"))
      out = await postJudgment("country", { org_id: r!.object.id, country: country.value.trim().toUpperCase(), note: note.value.trim() });
    else if (r!.kind === "same_drug")
      out = await postJudgment("same-drug", {
        drug_a: r!.object.id,
        drug_b: r!.other!.id,
        verdict: props.action,
        keep: props.action === "same" ? keep.value : undefined,
        note: note.value.trim(),
      });
    else
      out = await postJudgment("same-company", {
        org_a: r!.object.id,
        org_b: r!.other!.id,
        verdict: props.action,
        keep: props.action === "same" ? keep.value : undefined,
        parent: props.action === "subsidiary" ? keep.value : undefined,
        note: note.value.trim(),
      });
    emit("done", out);
  } catch (e) {
    error.value = e instanceof Error ? e.message : "没有写成功";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <el-dialog :model-value="open" :title="title" width="480px" @close="emit('close')">
    <template v-if="row && !revokeId">
      <p>
        <strong>{{ row.object.name }}</strong>
        <template v-if="row.other"> ／ <strong>{{ row.other.name }}</strong></template>
      </p>
      <el-form label-position="top">
        <el-form-item v-if="action === 'country_other'" label="改成哪个国家（两位代码，如 US）">
          <el-input v-model="country" maxlength="2" style="width: 100px" />
        </el-form-item>
        <el-form-item v-if="action === 'same' && row.other" label="留哪一个当主对象">
          <el-radio-group v-model="keep">
            <el-radio :value="row.object.id">{{ row.object.name }}</el-radio>
            <el-radio :value="row.other.id">{{ row.other.name }}</el-radio>
          </el-radio-group>
          <div class="muted">不选就按默认：中文名的、试验多的、名字短的</div>
        </el-form-item>
        <el-form-item v-if="action === 'subsidiary' && row.other" label="哪一家是集团（母公司）">
          <el-radio-group v-model="keep">
            <el-radio :value="row.object.id">{{ row.object.name }}</el-radio>
            <el-radio :value="row.other.id">{{ row.other.name }}</el-radio>
          </el-radio-group>
        </el-form-item>
      </el-form>
    </template>
    <p v-else class="muted">撤销也会留痕；之前被盖掉的结论会回来。</p>
    <el-input v-model="note" type="textarea" :rows="3" maxlength="500" placeholder="备注（必填）：凭什么这样判" />
    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" style="margin-top: 8px" />
    <template #footer>
      <el-button @click="emit('close')">取消</el-button>
      <el-button type="primary" :loading="busy" @click="submit">确定</el-button>
    </template>
  </el-dialog>
</template>
