import { test } from 'node:test';
import assert from 'node:assert/strict';
import { displayJobTitle, isDomestic, sdeiPositionListUrl, type Job } from '../lib/jobs.ts';
import { announcementAction } from '../lib/job-sources.ts';

void test('SDEI broken detail has a separate public list fallback without rewriting identity', () => {
  const url = 'https://school.gxjy.sdei.edu.cn/lcu/school/companyissueinfo/edit1/21395';
  assert.equal(sdeiPositionListUrl(url), 'https://school.gxjy.sdei.edu.cn/lcu/front/JiuYeInfo?type=zwxx');
  for (const invalid of [url.replace('sdei.edu.cn', 'sdei.edu.cn.evil.test'), 'javascript:alert(1)', url.replace('/edit1/21395', '/list1'), url.replace('https://', 'https://user:password@')]) {
    assert.equal(sdeiPositionListUrl(invalid), null);
  }
});

void test('missing employer title does not promise a working original page or invent a company', () => {
  assert.equal(displayJobTitle({title: '招聘单位见原页面 · 销售代表', company: ''}), '单位名称待核实 · 销售代表');
  assert.equal(displayJobTitle({title: '招聘单位见原页面 · 销售代表', company: '测试公司'}), '测试公司 · 销售代表');
  assert.equal(displayJobTitle({title: '已有公司 · 销售代表', company: ''}), '已有公司 · 销售代表');
});

void test('official list-search portals use search CTA and flag listSearch while keeping unique URL', () => {
  const url = 'https://ehr.qdboffice.com:7000/TalentRecruit/social?aisiteOutPageId=b389#job=2092901228192415744';
  const job = {
    id: 'qdccb-1',
    source_id: 'qdccb-recruitment',
    source_name: '青岛银行 · 官方招聘',
    source_url: url,
    application_url: url,
    title: '数字化转型专员',
  } as Job;
  const action = announcementAction(job);
  assert.equal(action.url, url);
  assert.equal(action.label, '前往官网搜索');
  assert.equal(action.listSearch, true);
});

void test('Central Asia work location is excluded from default domestic opportunities', () => {
  const job = {
    id: 'sdgold-ca-1',
    title: '地质技术员',
    company: '山金国际矿业有限公司',
    cities: [],
    location_evidence: ['工作地点：中亚'],
  } as unknown as Job;
  assert.equal(isDomestic(job), false);
});
