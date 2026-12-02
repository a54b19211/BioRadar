<script setup lang="ts">
// 一次判断的对话框（M60）：等人核清单和对象页都用它。备注必填；写成功后发 done，页面刷新清单。
// 学生模式（submit）：不直接写，只提交给老师；先在框里选"是/不是"，提交后发 submitted。
import { computed, ref, watch } from "vue";
import EvidenceBlock from "./EvidenceBlock.vue";
import {
  getTrialEvidence,
  getReasons,
  postJudgment,
  revokeJudgment,
  submitJudgment,
  type EvidenceSide,
  type PendingRow,
  type JudgmentResult,
  type Reasons,
  type SubmitBody,
} from "../api";

const props = defineProps<{ row: PendingRow | null; action: string; revokeId?: number | null; asStudent?: boolean }>();
const emit = defineEmits<{ (e: "done", r: JudgmentResult): void; (e: "submitted"): void; (e: "close"): void }>();

const note = ref("");
const country = ref("CN");
const keep = ref("");
const act = ref("");
const busy = ref(false);
const error = ref("");
const reason = ref("");
const reasons = ref<Reasons | null>(null);
const evidence = ref<EvidenceSide[] | null>(null);
const evLoading = ref(false);
const openedAt = ref(0); // 打开这一屏的时刻，提交时算用时
// 两边都要有看得见的出处（试验，或清单那行的来历说明）才能判
const noEvidence = computed(() => !!evidence.value && evidence.value.some((s) => s.trials_n === 0 && !s.origin));

async function loadEvidence() {
  evidence.value = null;
  const r = props.row;
  if (!r || props.revokeId) return;
  evLoading.value = true;
  try {
    evidence.value = (await getTrialEvidence([r.object.id, ...(r.other ? [r.other.id] : [])])).evidence;
    if (props.asStudent && !reasons.value) reasons.value = await getReasons();
  } catch {
    evidence.value = null;
  } finally {
    evLoading.value = false;
  }
}

const open = computed(() => !!props.row || !!props.revokeId);
watch(open, (v) => {
  if (v) {
    reason.value = "";
    openedAt.value = Date.now();
    loadEvidence();
    note.value = "";
    error.value = "";
    keep.value = props.asStudent ? "" : (props.row?.object.id ?? ""); // 学生：打开时什么都不预选
    act.value = props.asStudent ? "" : props.action;
    country.value = props.action === "country_other" ? "" : "CN";
  }
});
watch(act, (a) => {
  if (a.startsWith("country")) country.value = a === "country_other" ? "" : "CN";
});

const OPTIONS: Record<string, { v: string; t: string }[]> = {
  country: [
    { v: "country_cn", t: "是中国企业" },
    { v: "country_other", t: "不是（改成别的国家）" },
  ],
  same_drug: [
    { v: "same", t: "是同一个" },
    { v: "different", t: "不是同一个" },
  ],
  same_company: [
    { v: "same", t: "同一家" },
    { v: "different", t: "不是同一家" },
    { v: "subsidiary", t: "是子公司" },
  ],
};

// 学生的四个选项：是 / 不是 / 拿不准 / 这不是药名（公司国别没有后两个）
const studentOptions = (kind: string) => [
  ...(OPTIONS[kind] ?? []),
  ...(kind === "country" ? [] : [{ v: "unsure", t: "拿不准" }]),
  ...(kind === "same_drug" ? [{ v: "not_drug", t: "这不是药名" }] : []),
];
// “只差大小写、空格、连字符”只在两个写法去掉大小写、空格、连字符后相同时才能选（后端同样拒）
const squash = (n?: string | null) => (n ?? "").toLowerCase().replace(/[\s\-\u2010-\u2015\u2212_]/g, "");
const sameWhenSquashed = computed(() => {
  const s = evidence.value;
  return !!s && s.length >= 2 && !!s[0].name && squash(s[0].name) === squash(s[1].name);
});
const isChoice = () => act.value === "unsure" || act.value === "not_drug";

const title = computed(
  () =>
    ({
      country_cn: "确认是中国企业",
      country_other: "确认不是中国企业（改成别的国家）",
      same: "确认是同一个",
      different: "确认不是同一个",
      subsidiary: "确认是子公司",
      revoke: "撤销这次判断",
    })[props.revokeId ? "revoke" : act.value] ?? "判断",
);

function submitBody(r: PendingRow, n: string): SubmitBody {
  const extra = {
    seconds: Math.max(0, Math.round((Date.now() - openedAt.value) / 1000)),
    reason_code: act.value === "same" ? reason.value : undefined,
    choice: isChoice() ? (act.value as "unsure" | "not_drug") : undefined,
  };
  return { ...bodyOf(r, n), ...extra };
}

function bodyOf(r: PendingRow, n: string): SubmitBody {
  if (r.kind === "country") return { kind: "country", org_id: r.object.id, country: country.value.trim().toUpperCase(), note: n };
  if (r.kind === "same_drug")
    return { kind: "same_drug", drug_a: r.object.id, drug_b: r.other!.id, verdict: isChoice() ? undefined : act.value, keep: act.value === "same" ? keep.value : undefined, note: n };
  return {
    kind: "same_company",
    org_a: r.object.id,
    org_b: r.other!.id,
    verdict: isChoice() ? undefined : act.value,
    keep: act.value === "same" ? keep.value : undefined,
    parent: act.value === "subsidiary" ? keep.value : undefined,
    note: n,
  };
}

async function submit() {
  if (!act.value) {
    error.value = "先选一个判断";
    return;
  }
  if (!note.value.trim()) {
    error.value = "备注必填：写一句为什么这样判";
    return;
  }
  if (props.asStudent && noEvidence.value) {
    error.value = "这一条有一边看不到出处，先不能判";
    return;
  }
  if (props.asStudent && act.value === "same" && props.row?.kind !== "country") {
    if (reason.value === "case_space_hyphen" && !sameWhenSquashed.value) {
      error.value = "这两个写法去掉大小写、空格、连字符后并不相同，不能选这一条";
      return;
    }
    if (!reason.value) {
      error.value = "选“是同一个”要从理由里选一条";
      return;
    }
    if (reason.value === "other" && note.value.trim().length < (reasons.value?.other_note_min ?? 6)) {
      error.value = "选“其他”要在备注里写清楚";
      return;
    }
  }
  busy.value = true;
  error.value = "";
  try {
    const r = props.row;
    if (props.asStudent) {
      await submitJudgment(submitBody(r!, note.value.trim()));
      emit("submitted");
      return;
    }
    let out: JudgmentResult;
    if (props.revokeId) out = await revokeJudgment(props.revokeId, note.value.trim());
    else if (act.value.startsWith("country"))
      out = await postJudgment("country", { org_id: r!.object.id, country: country.value.trim().toUpperCase(), note: note.value.trim() });
    else if (r!.kind === "same_drug")
      out = await postJudgment("same-drug", {
        drug_a: r!.object.id,
        drug_b: r!.other!.id,
        verdict: act.value,
        keep: act.value === "same" ? keep.value : undefined,
        note: note.value.trim(),
      });
    else
      out = await postJudgment("same-company", {
        org_a: r!.object.id,
        org_b: r!.other!.id,
        verdict: act.value,
        keep: act.value === "same" ? keep.value : undefined,
        parent: act.value === "subsidiary" ? keep.value : undefined,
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
  <el-dialog :model-value="open" :title="asStudent ? '提交判断' : title" width="680px" @close="emit('close')">
    <template v-if="row && !revokeId">
      <p>
        <strong>{{ row.object.name }}</strong>
        <template v-if="row.other"> ／ <strong>{{ row.other.name }}</strong></template>
      </p>
      <EvidenceBlock :sides="evidence" :loading="evLoading" />
      <p v-if="asStudent" class="muted">你的判断先交给老师，老师通过后才生效；通过之前对象不会变。</p>
      <el-form label-position="top">
        <el-form-item v-if="asStudent" label="你的判断">
          <el-radio-group v-model="act">
            <el-radio v-for="o in studentOptions(row.kind)" :key="o.v" :value="o.v">{{ o.t }}</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="asStudent && act === 'same' && row.kind !== 'country'" label="为什么是同一个（必选一条）">
          <el-radio-group v-model="reason">
            <el-radio v-for="r in reasons?.same_reasons ?? []" :key="r.code" :value="r.code" :disabled="r.code === 'case_space_hyphen' && !sameWhenSquashed">{{ r.label }}</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="act === 'country_other'" label="改成哪个国家（两位代码，如 US）">
          <el-input v-model="country" maxlength="2" style="width: 100px" />
        </el-form-item>
        <el-form-item v-if="act === 'same' && row.other" label="留哪一个当主对象">
          <el-radio-group v-model="keep">
            <el-radio :value="row.object.id">{{ row.object.name }}</el-radio>
            <el-radio :value="row.other.id">{{ row.other.name }}</el-radio>
          </el-radio-group>
          <div class="muted">不选就按默认：中文名的、试验多的、名字短的</div>
        </el-form-item>
        <el-form-item v-if="act === 'subsidiary' && row.other" label="哪一家是集团（母公司）">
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
      <el-button type="primary" :loading="busy" @click="submit">{{ asStudent ? "提交给老师" : "确定" }}</el-button>
    </template>
  </el-dialog>
</template>
