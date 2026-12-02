// node --experimental-strip-types --test tests/judgeLogic.test.ts
import assert from "node:assert/strict";
import { test } from "node:test";
import { basisFor, buildCountryBody, chosenValue, DEFAULT_BASIS, validateCountry, type CountryForm } from "../src/judgeLogic.ts";

const base: CountryForm = { pick: "", country: "", reason: "", note: "", missing: "", disagree: "", agree: null };
const f = (o: Partial<CountryForm>): CountryForm => ({ ...base, ...o });

test("什么都不选不能交", () => {
  assert.match(validateCountry(base), /先选/);
});
test("选了没选理由不能交", () => {
  assert.match(validateCountry(f({ pick: "cn" })), /理由/);
  assert.equal(validateCountry(f({ pick: "cn", reason: "hq_or_main_place_cn" })), "");
});
test("选其他要写备注", () => {
  assert.match(validateCountry(f({ pick: "cn", reason: "other", note: "短" })), /备注/);
  assert.equal(validateCountry(f({ pick: "cn", reason: "other", note: "年报首页写明总部在上海" })), "");
});
test("不是：国家代码两位", () => {
  assert.match(validateCountry(f({ pick: "other", country: "U", reason: "other" })), /国家代码/);
  assert.equal(validateCountry(f({ pick: "other", country: "us", reason: "other", note: "年报首页写明总部在美国" })), "");
});
test("和初判不一致必须写说明；一致或取不到不用", () => {
  assert.match(validateCountry(f({ pick: "cn", reason: "hq_or_main_place_cn", agree: false })), /不一致/);
  assert.equal(validateCountry(f({ pick: "cn", reason: "hq_or_main_place_cn", agree: false, disagree: "年报写的是新加坡总部" })), "");
  assert.equal(validateCountry(f({ pick: "cn", reason: "hq_or_main_place_cn", agree: true })), "");
  assert.equal(validateCountry(f({ pick: "cn", reason: "hq_or_main_place_cn", agree: null })), "");
});
test("依据不够：只要写缺什么，不要理由", () => {
  assert.match(validateCountry(f({ pick: "insufficient" })), /缺什么/);
  assert.equal(validateCountry(f({ pick: "insufficient", missing: "没有年报，查不到注册地" })), "");
});
test("选完才能问初判", () => {
  assert.equal(chosenValue("", ""), "");
  assert.equal(chosenValue("cn", ""), "CN");
  assert.equal(chosenValue("other", "u"), "");
  assert.equal(chosenValue("other", "us"), "US");
  assert.equal(chosenValue("unsure", ""), "");
});
test("提交体：带上点开的出处、用时、不一致说明；备注为空时用理由短句", () => {
  const b = buildCountryBody(f({ pick: "cn", reason: "hq_or_main_place_cn", agree: false, disagree: "年报写的是新加坡总部" }), "ORG1", {
    seconds: 41,
    opened: ["https://sec.gov/x"],
    labelOf: () => "总部或主要营业地在中国",
  });
  assert.deepEqual(b, {
    kind: "country",
    org_id: "ORG1",
    seconds: 41,
    source_opened: ["https://sec.gov/x"],
    country: "CN",
    reason_code: "hq_or_main_place_cn",
    note: "总部或主要营业地在中国",
    pick_shown: true,
    disagree_note: "年报写的是新加坡总部",
  });
  const c = buildCountryBody(f({ pick: "insufficient", missing: "缺年报" }), "ORG1", { seconds: 5, opened: [], labelOf: (x) => x });
  assert.equal(c.choice, "insufficient");
  assert.equal(c.note, "缺年报");
  assert.equal(c.country, undefined);
});
test("拿不准：不要理由，备注空用默认，不带国家", () => {
  assert.equal(validateCountry(f({ pick: "unsure" })), "");
  const u = buildCountryBody(f({ pick: "unsure" }), "ORG1", { seconds: 5, opened: [], labelOf: (x) => x });
  assert.equal(u.choice, "unsure");
  assert.equal(u.note, "拿不准");
  assert.equal(u.reason_code, undefined);
  assert.equal(u.country, undefined);
});
test("理由选项：是中国给 cn+any，不是给 not_cn+any，拿不准和依据不够没有", () => {
  assert.deepEqual(basisFor("cn", DEFAULT_BASIS).map((b) => b.side), ["cn", "cn", "cn", "cn", "any"]);
  assert.deepEqual(basisFor("other", DEFAULT_BASIS).map((b) => b.side), ["not_cn", "not_cn", "not_cn", "not_cn", "any"]);
  assert.equal(basisFor("unsure", DEFAULT_BASIS).length, 0);
  assert.equal(basisFor("insufficient", DEFAULT_BASIS).length, 0);
});

import { buildDrugBody, validateDrug, type DrugForm } from "../src/judgeLogic.ts";
const d0: DrugForm = { pick: "", reason: "", note: "", missing: "", suggested: "", otherMin: 6, reasonOff: false, squashedMismatch: false };
const d = (o: Partial<DrugForm>): DrugForm => ({ ...d0, ...o });
test("同药认药：没选、缺理由、灰理由、其他要写备注", () => {
  assert.equal(validateDrug(d({})), "先选一个判断");
  assert.match(validateDrug(d({ pick: "same" })), /理由/);
  assert.match(validateDrug(d({ pick: "cand:x", reason: "a", reasonOff: true })), /不成立/);
  assert.match(validateDrug(d({ pick: "same", reason: "other" })), /备注/);
  assert.equal(validateDrug(d({ pick: "different" })), "");
  assert.equal(validateDrug(d({ pick: "unsure" })), "");
  assert.match(validateDrug(d({ pick: "insufficient", missing: "短" })), /缺什么/);
});
test("同药认药：提交体字段和旧对话框一致，带 source_opened", () => {
  const x = { a: "drug:1", b: "drug:2", seconds: 5, opened: ["https://x"], labelOfReason: (c: string) => `理由${c}` };
  const same = buildDrugBody(d({ pick: "same", reason: "r1" }), { kind: "same_drug", ...x });
  assert.deepEqual([same.kind, same.drug_a, same.drug_b, same.verdict, same.reason_code, same.note, same.source_opened], ["same_drug", "drug:1", "drug:2", "same", "r1", "理由r1", ["https://x"]]);
  const cand = buildDrugBody(d({ pick: "cand:A1", reason: "r2" }), { kind: "drug_link", ...x });
  assert.deepEqual([cand.kind, cand.drug, cand.anchor, cand.reason_code, cand.choice], ["drug_link", "drug:1", "A1", "r2", undefined]);
  const none = buildDrugBody(d({ pick: "none_of_these", suggested: " abc " }), { kind: "drug_link", ...x });
  assert.deepEqual([none.choice, none.suggested_name, none.reason_code, none.anchor], ["none_of_these", "abc", undefined, undefined]);
});

test("药名判断：不是药名要选小类，是药名不要理由，提交体带 choice", () => {
  const n = (o: Partial<DrugForm>) => d({ kind: "not_drug_name", ...o });
  assert.match(validateDrug(n({ pick: "not_drug" })), /小类/);
  assert.equal(validateDrug(n({ pick: "is_drug" })), "");
  assert.equal(validateDrug(n({ pick: "not_drug", reason: "dosage_only" })), "");
  assert.match(validateDrug(n({ pick: "not_drug", reason: "other" })), /备注/);
  const x = { a: "drug:9", seconds: 3, opened: [], labelOfReason: (c: string) => `小类${c}` };
  const yes = buildDrugBody(n({ pick: "is_drug" }), { kind: "not_drug_name", ...x });
  assert.deepEqual([yes.kind, yes.drug, yes.choice, yes.reason_code], ["not_drug_name", "drug:9", "is_drug", undefined]);
  const no = buildDrugBody(n({ pick: "not_drug", reason: "dosage_only" }), { kind: "not_drug_name", ...x });
  assert.deepEqual([no.choice, no.reason_code, no.note], ["not_drug", "dosage_only", "小类dosage_only"]);
});

import { consequenceText } from "../src/judgeLogic.ts";
import { countryLabel, countryZh } from "../src/countries.ts";
test("后果那句：没选不写答案，选了才写，拿不准不改动", () => {
  assert.equal(consequenceText("country", "", "", 122), "选了以后这里告诉你后果。");
  assert.match(consequenceText("country", "cn", "", 122), /^它的 122 个试验会算中国申办方；老师通过后才生效，能撤。$/);
  assert.match(consequenceText("country", "other", "us", 122, undefined, countryLabel), /不算中国申办方，记成 美国（US）；老师通过后才生效/);
  assert.match(consequenceText("country", "other", "", 122), /填好国家代码/);
  assert.match(consequenceText("country", "unsure", "", 122), /不改动/);
  assert.match(consequenceText("country", "insufficient", "", 122), /不改动/);
  assert.equal(consequenceText("same_drug", "", "", undefined), "选了以后这里告诉你后果。");
  assert.equal(consequenceText("same_drug", "same", "", undefined, "两个药对象合并。"), "两个药对象合并。");
});
test("国家中文名：英文名和代码都认，没有的保留原样", () => {
  assert.deepEqual([countryZh("China"), countryZh("us"), countryZh("Korea, Republic of"), countryZh("Narnia")], ["中国", "美国", "韩国", "Narnia"]);
});
