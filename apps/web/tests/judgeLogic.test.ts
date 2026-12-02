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
