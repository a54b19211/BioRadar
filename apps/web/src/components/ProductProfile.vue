<script setup lang="ts">
// 上市产品页（T1-06 链一）：整块来自 Atlas 的《09》函数“产品.档案”，页面只摆，不自己算。
// 持有人和生产企业分两块不混；每行点得回原件（目录集那一条，写明是哪一栏、哪一版）；七个方向的槽位没有来源，写“未知”。
import { computed, defineComponent, h, ref, type PropType } from "vue";
import { RouterLink } from "vue-router";
import type { ProductProfile, ProductRow, ProductSource } from "../api";

// 一格出处：原件标题（点开是目录集那一条），哪一栏、哪一版
const SourceCell = defineComponent({
  props: { s: { type: Object as PropType<ProductSource | null>, default: null } },
  setup(props) {
    return () => {
      const s = props.s;
      if (!s) return h("span", "—");
      const link = s.url
        ? h("a", { href: s.url, target: "_blank", rel: "noopener" }, `原件《${s.title || "目录集"}》`)
        : h("span", { style: "color:#777" }, "原件暂时读不到");
      return h("span", [link, h("div", { style: "color:#777;font-size:12px" }, `${s.at ? `“${s.at}”一栏，` : ""}${s.version}（版本 ${s.version_label}）`)]);
    };
  },
});

// 持有人、生产企业：名字和已有公司对象整串相同的，列成候选链过去（不算连上、不算认准）
const SameName = defineComponent({
  props: { row: { type: Object as PropType<ProductRow>, required: true } },
  setup(props) {
    return () =>
      (props.row.same_name_orgs ?? []).length
        ? h(
            "div",
            { style: "color:#9a6b00;font-size:12px" },
            (props.row.same_name_orgs ?? []).flatMap((o) => [
              `${o.note}：`,
              h(RouterLink, { to: `/object/${encodeURIComponent(o.ref)}` }, () => o.name),
              " ",
            ]),
          )
        : null;
  },
});

const props = defineProps<{ p: ProductProfile }>();
const to = (target: string) => `/object/${encodeURIComponent(target)}`;
const part = (s: string) => props.p.rows.filter((r) => r.section === s);
const basic = computed(() => props.p.rows.filter((r) => ["身份", "名字", "属性"].includes(r.section)));
const ings = computed(() => part("成分"));
const holders = computed(() => part("上市许可持有人"));
const makers = computed(() => part("生产企业"));
const showDetail = ref(false);
const showUnknown = ref(false);
// 药学方向：原件写明了的槽位照摆（带出处），没来源的收起来，只说有几个
const filledSlots = computed(() => props.p.slots.flatMap((d) => d.slots.filter((x) => x.value !== "未知").map((x) => ({ ...x, direction: d.direction }))));
const unknownSlots = computed(() => props.p.slots.map((d) => ({ direction: d.direction, names: d.slots.filter((x) => x.value === "未知").map((x) => x.name) })).filter((d) => d.names.length));
const unknownCount = computed(() => unknownSlots.value.reduce((n, d) => n + d.names.length, 0));
const valid = (r: ProductRow) => (r.valid ? `起：${r.valid.from}；止：${r.valid.to}` : "—");
</script>

<template>
  <section class="prod">
    <p class="muted">
      口径：{{ p.statement }}
      <el-link type="primary" :underline="false" @click="showDetail = !showDetail">{{ showDetail ? "收起" : "展开看口径" }}</el-link>
    </p>
    <p v-if="showDetail" class="muted">{{ p.statement_detail }}</p>
    <p class="muted">
      合计：成分 {{ p.total?.["成分"] }} 个（已连上 {{ p.total?.["已连上的成分（不重复的药对象）"] }}，缺关联 {{ p.total?.["缺关联的成分"] }}）；
      上市许可持有人 {{ p.total?.["上市许可持有人"] }} 家；生产企业 {{ p.total?.["生产企业"] }} 家；清单共 {{ p.total?.["清单行数"] }} 行，每行都是原件写明的事实。
    </p>

    <h3>批文、名字和属性</h3>
    <el-table :data="basic" size="small">
      <el-table-column prop="section" label="类" width="70" />
      <el-table-column prop="label" label="说的是什么" width="170" />
      <el-table-column prop="text" label="原件写的" min-width="240" />
      <el-table-column prop="origin" label="来路" width="120" />
      <el-table-column label="出处" min-width="230">
        <template #default="{ row }"><SourceCell :s="row.source" /></template>
      </el-table-column>
    </el-table>
    <p class="muted">商品名和带剂型的药品名称是这个产品的别名，不当成分。</p>

    <h3>成分（{{ ings.length }}）<span class="blockstate">{{ p.status_blocks?.["成分"] }}</span></h3>
    <el-table :data="ings" size="small">
      <el-table-column prop="label" label="" width="90" />
      <el-table-column prop="text" label="原件写的成分" width="140" />
      <el-table-column label="连到" min-width="260">
        <template #default="{ row }">
          <template v-if="row.link === '已连上'">
            <el-tag size="small" type="success">已连上</el-tag>
            <router-link :to="to(row.ref)">{{ row.linked_name }}</router-link>（原件写：{{ row.text }}）
            <el-tag v-if="row.skeleton" size="small" effect="plain">{{ row.skeleton }}</el-tag>
            <div class="muted">{{ row.basis }}</div>
          </template>
          <template v-else>
            <el-tag size="small" type="warning">缺关联</el-tag>
            <span>{{ row.reason }}</span>
            <div v-for="c in row.candidates ?? []" :key="c.ref" class="muted">
              候选：<router-link :to="to(c.ref)">{{ c.name }}</router-link>（原件写：{{ row.text }}），待人核<span v-if="c.found_by">；怎么找到的：{{ c.found_by }}</span><span v-if="c.state">；{{ c.state }}</span><span v-if="c.skeleton">；{{ c.skeleton }}</span>
            </div>
          </template>
        </template>
      </el-table-column>
      <el-table-column prop="origin" label="来路" width="120" />
      <el-table-column label="生效起止" width="150"><template #default="{ row }">{{ valid(row) }}</template></el-table-column>
      <el-table-column label="出处" min-width="200"><template #default="{ row }"><SourceCell :s="row.source" /></template></el-table-column>
    </el-table>

    <h3>上市许可持有人（{{ holders.length }}）<span class="blockstate">{{ p.status_blocks?.["公司"] }}</span></h3>
    <p v-if="!holders.length" class="muted">原件没写。</p>
    <el-table v-else :data="holders" size="small">
      <el-table-column label="名称（原件写的）" min-width="260"><template #default="{ row }">{{ row.text }}<SameName :row="row" /></template></el-table-column>
      <el-table-column prop="company" label="公司" width="110" />
      <el-table-column prop="origin" label="来路" width="120" />
      <el-table-column label="生效起止" width="150"><template #default="{ row }">{{ valid(row) }}</template></el-table-column>
      <el-table-column label="出处" min-width="200"><template #default="{ row }"><SourceCell :s="row.source" /></template></el-table-column>
    </el-table>

    <h3>生产企业（{{ makers.length }}）<span class="blockstate">{{ p.status_blocks?.["公司"] }}</span></h3>
    <p v-if="!makers.length" class="muted">原件没写。</p>
    <el-table v-else :data="makers" size="small">
      <el-table-column label="名称（原件写的）" min-width="260"><template #default="{ row }">{{ row.text }}<span v-if="row.label !== '生产企业'" class="muted">　{{ row.label.replace("生产企业", "") }}</span><SameName :row="row" /></template></el-table-column>
      <el-table-column prop="address" label="地址" width="90" />
      <el-table-column prop="site" label="厂区" width="70" />
      <el-table-column prop="company" label="公司" width="110" />
      <el-table-column prop="origin" label="来路" width="120" />
      <el-table-column label="生效起止" width="150"><template #default="{ row }">{{ valid(row) }}</template></el-table-column>
      <el-table-column label="出处" min-width="200"><template #default="{ row }"><SourceCell :s="row.source" /></template></el-table-column>
    </el-table>
    <p class="muted">国内没有可用的生产场地编号：只按企业名记；同名企业有几个厂区的，这里分不开。</p>

    <template v-if="p.clues.length">
      <h3>可能相关，待核对（不算进上面的数）</h3>
      <div v-for="c in p.clues" :key="c.ref" class="linkrow">
        <el-tag size="small" type="info" effect="plain">线索 · {{ c.origin }}</el-tag>
        <router-link :to="to(c.ref)">{{ c.text }}</router-link>
      </div>
    </template>

    <h3>药学方向（挂在产品层的：制剂、质量、临床药学、药事管理）</h3>
    <el-table v-if="filledSlots.length" :data="filledSlots" size="small">
      <el-table-column prop="direction" label="方向" width="100" />
      <el-table-column prop="name" label="槽位" width="160" />
      <el-table-column prop="value" label="原件写的" min-width="160" />
      <el-table-column prop="origin" label="来路" width="120" />
      <el-table-column label="出处" min-width="230"><template #default="{ row }"><SourceCell :s="row.source" /></template></el-table-column>
    </el-table>
    <p class="muted">
      还没有来源的槽位 {{ unknownCount }} 个
      <el-link type="primary" :underline="false" @click="showUnknown = !showUnknown">{{ showUnknown ? "收起" : "展开" }}</el-link>
    </p>
    <div v-if="showUnknown">
      <p v-for="d in unknownSlots" :key="d.direction" class="muted">{{ d.direction }}：{{ d.names.map((n) => n + "：未知").join("；") }}</p>
    </div>
  </section>
</template>


<style scoped>
.prod h3 {
  margin-top: 18px;
}
.row {
  display: flex;
  gap: 10px;
  align-items: center;
}
.muted {
  color: #777;
  font-size: 13px;
}
.blockstate {
  margin-left: 10px;
  font-size: 13px;
  font-weight: normal;
  color: #9a6b00;
}
.cand {
  margin-right: 8px;
}
.slot {
  display: inline-block;
  margin-right: 14px;
}
.linkrow {
  display: flex;
  gap: 8px;
  align-items: center;
  margin: 6px 0;
}
</style>
