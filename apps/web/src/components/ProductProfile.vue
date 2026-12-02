<script setup lang="ts">
// 上市产品页（T1-06 链一）：整块来自 Atlas 的《09》函数“产品.档案”，页面只摆，不自己算。
// 持有人和生产企业分两块不混；每行点得回原件（目录集那一条，写明是哪一栏、哪一版）；七个方向的槽位没有来源，写“未知”。
import { computed, defineComponent, h, type PropType } from "vue";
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
      return h("span", [link, h("div", { style: "color:#777;font-size:12px" }, `${s.at ? `“${s.at}”一栏，` : ""}${s.version}`)]);
    };
  },
});

const props = defineProps<{ p: ProductProfile }>();
const to = (target: string) => `/object/${encodeURIComponent(target)}`;
const part = (s: string) => props.p.rows.filter((r) => r.section === s);
const basic = computed(() => props.p.rows.filter((r) => ["身份", "名字", "属性"].includes(r.section)));
const ings = computed(() => part("成分"));
const holders = computed(() => part("上市许可持有人"));
const makers = computed(() => part("生产企业"));
const tone = computed(() => (props.p.status?.text === "正常" ? "success" : "warning"));
const valid = (r: ProductRow) => (r.valid ? `起：${r.valid.from}；止：${r.valid.to}` : "—");
</script>

<template>
  <section class="prod">
    <div class="row">
      <el-tag :type="tone" effect="dark">{{ p.status?.text }}</el-tag>
      <span v-if="p.status?.note" class="muted">{{ p.status.note }}</span>
    </div>
    <p class="muted">口径：{{ p.statement }}</p>
    <p class="muted">
      合计：成分 {{ p.total?.["成分"] }} 个（已连上 {{ p.total?.["已连上的成分（不重复的药对象）"] }}，缺关联 {{ p.total?.["缺关联的成分"] }}）；
      上市许可持有人 {{ p.total?.["上市许可持有人"] }} 家；生产企业 {{ p.total?.["生产企业"] }} 家；清单共 {{ p.total?.["清单行数"] }} 行，每行都是原件写明的事实。
    </p>

    <h3>批文、名字和属性</h3>
    <el-table :data="basic" size="small">
      <el-table-column prop="section" label="类" width="70" />
      <el-table-column prop="label" label="说的是什么" width="170" />
      <el-table-column prop="text" label="原件写的" min-width="240" />
      <el-table-column label="出处" min-width="230">
        <template #default="{ row }"><SourceCell :s="row.source" /></template>
      </el-table-column>
    </el-table>
    <p class="muted">商品名和带剂型的药品名称是这个产品的别名，不当成分。</p>

    <h3>成分（{{ ings.length }}）</h3>
    <el-table :data="ings" size="small">
      <el-table-column prop="label" label="" width="90" />
      <el-table-column prop="text" label="原件写的成分" width="140" />
      <el-table-column label="连到" min-width="260">
        <template #default="{ row }">
          <template v-if="row.link === '已连上'">
            <el-tag size="small" type="success">已连上</el-tag>
            <router-link :to="to(row.ref)">{{ row.linked_name }}</router-link>
            <div class="muted">{{ row.basis }}</div>
          </template>
          <template v-else>
            <el-tag size="small" type="warning">缺关联</el-tag>
            <span>{{ row.reason }}</span>
            <div v-if="row.candidates?.length" class="muted">
              候选：<router-link v-for="c in row.candidates" :key="c.ref" :to="to(c.ref)" class="cand">{{ c.name }}</router-link>（没连，待人核）
            </div>
          </template>
        </template>
      </el-table-column>
      <el-table-column label="生效起止" width="150"><template #default="{ row }">{{ valid(row) }}</template></el-table-column>
      <el-table-column label="出处" min-width="200"><template #default="{ row }"><SourceCell :s="row.source" /></template></el-table-column>
    </el-table>

    <h3>上市许可持有人（{{ holders.length }}）</h3>
    <p v-if="!holders.length" class="muted">原件没写。</p>
    <el-table v-else :data="holders" size="small">
      <el-table-column prop="text" label="名称（原件写的）" min-width="240" />
      <el-table-column prop="company" label="公司" width="110" />
      <el-table-column label="生效起止" width="150"><template #default="{ row }">{{ valid(row) }}</template></el-table-column>
      <el-table-column label="出处" min-width="200"><template #default="{ row }"><SourceCell :s="row.source" /></template></el-table-column>
    </el-table>

    <h3>生产企业（{{ makers.length }}）</h3>
    <p v-if="!makers.length" class="muted">原件没写。</p>
    <el-table v-else :data="makers" size="small">
      <el-table-column label="名称（原件写的）" min-width="240"><template #default="{ row }">{{ row.text }}<span v-if="row.label !== '生产企业'" class="muted">　{{ row.label.replace("生产企业", "") }}</span></template></el-table-column>
      <el-table-column prop="address" label="地址" width="90" />
      <el-table-column prop="site" label="厂区" width="70" />
      <el-table-column prop="company" label="公司" width="110" />
      <el-table-column label="生效起止" width="150"><template #default="{ row }">{{ valid(row) }}</template></el-table-column>
      <el-table-column label="出处" min-width="200"><template #default="{ row }"><SourceCell :s="row.source" /></template></el-table-column>
    </el-table>
    <p class="muted">国内没有可用的生产场地编号：只按企业名记；同名企业有几个厂区的，这里分不开。</p>

    <template v-if="p.clues.length">
      <h3>可能相关，待核对（不算进上面的数）</h3>
      <div v-for="c in p.clues" :key="c.ref" class="linkrow">
        <el-tag size="small" type="info" effect="plain">线索</el-tag>
        <router-link :to="to(c.ref)">{{ c.text }}</router-link>
      </div>
    </template>

    <h3>药学七个方向</h3>
    <el-table :data="p.slots" size="small">
      <el-table-column prop="direction" label="方向" width="100" />
      <el-table-column label="槽位（还没有来源的写“未知”）" min-width="400">
        <template #default="{ row }">
          <span v-for="s in row.slots" :key="s.name" class="slot">{{ s.name }}：<b>{{ s.value }}</b></span>
        </template>
      </el-table-column>
    </el-table>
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
