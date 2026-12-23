import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  announcementAction,
  applyActiveChannel,
  extractJobChannels,
  findMissingSiblingIds,
  jobDetailUrl,
  mergeDetailRecords,
} from '../lib/job-sources.ts';
import type { Job } from '../lib/jobs.ts';
import { fixtureJob } from './fixtures/job.ts';
import { assessOpportunityValidity } from '../lib/opportunity-validity.ts';
import { isExpired } from '../lib/jobs.ts';

void test('lead without a valid URL opens details and repeated link failures fall back to the original', () => {
  const lead = fixtureJob({ source_url: '', application_url: null, provenance: '第三方线索' });
  assert.deepEqual(announcementAction(lead), { label: '查看详情', url: undefined });
  const portal = 'https://example.org/apply';
  const job = fixtureJob({ source_url: 'https://example.org/notice', application_url: portal,
    link_check: { url: portal, at: '2026-12-23T08:00:00+08:00', status: 'broken' } });
  assert.equal(announcementAction(job).url, job.source_url);
  assert.equal(applyActiveChannel(job, null).activeChannel.applicationUrl, null);
  assert.equal(announcementAction({ ...job, application_url: portal + '/new' }).url, portal + '/new');
});

void test('distinguish a recruitment portal, a corroborated link and an employer directory from applying', () => {
  const portal = fixtureJob({ source_url: '', application_url: 'https://job.byd.com/',
    application_priority: 2, application_evidence: '企业名称与已核对的招聘官网匹配' });
  assert.equal(announcementAction(portal).label, '进入招聘官网');
  assert.equal(announcementAction({ ...portal, application_priority: 5 }).label, '查看招聘入口');
  const directory = fixtureJob({ source_url: '', application_url: null, recruitment_lookup_url: 'https://zhaopin.pccpa.cn/hr/recruit/school' });
  assert.deepEqual(announcementAction(directory), { label: '去官网查找', url: directory.recruitment_lookup_url });
});

void test('cross-shard merge retains official application independently from the preferred notice', () => {
  const school = fixtureJob({ id: 'school', source_priority: 3, source_id: 'jobsdufe-announcements',
    source_name: '山东财经大学', source_url: 'https://school.example/notice', application_url: null });
  const enterprise = fixtureJob({ id: 'corp', source_priority: 1, source_id: 'hisense-campus',
    source_name: '企业官网', source_url: 'https://company.example/notice', application_url: null,
    application_email: 'hr@company.example', application_priority: 3 });
  const merged = mergeDetailRecords(school, school, [enterprise]);
  assert.equal(merged.source_id, 'hisense-campus');
  assert.equal(announcementAction(merged).label, '查看投递邮箱');
  assert.equal(applyActiveChannel(merged, school.source_url).activeChannel.sourceName, '山东财经大学');
});

void test('unavailable announcement keeps the saved detail, offers a repost and respects withdrawal', () => {
  const job = fixtureJob({ source_unavailable: true, listing_status: 'unconfirmed', deadline: null });
  assert.equal(announcementAction(job).url, undefined);
  assert.equal(assessOpportunityValidity(job, Date.now()).status, 'unconfirmed');
  assert.equal(isExpired(job), false);
  assert.equal(announcementAction({ ...job, alternate_source_url: 'https://example.org/repost' }).url,
    'https://example.org/repost');
  assert.equal(isExpired({ ...job, listing_status: 'withdrawn' }), true);
});

void test('details resolve both original buckets and split buckets by record ID', () => {
  const snapshot = { detail_shards: { aa: '/aa', ab1: '/ab1', ab23: '/ab23' } };
  assert.equal(jobDetailUrl(snapshot, 'aa0000'), '/aa');
  assert.equal(jobDetailUrl(snapshot, 'ab1234'), '/ab1');
  assert.equal(jobDetailUrl(snapshot, 'ab2345'), '/ab23');
  assert.equal(jobDetailUrl(snapshot, 'ab9999'), undefined);
  assert.equal(jobDetailUrl({ details_url: '/old' }, 'ab9999'), '/old');
});

void test('findMissingSiblingIds and mergeDetailRecords hydrate all cross-shard merged sources and body facts', () => {
  const browseJob: Job = fixtureJob({
    id: '8b2ad81270c384f7655c',
    company: '山东冠龙医疗用品有限公司',
    title: '山东冠龙医疗用品有限公司（冠龙医疗集团）2026/2027届校园招聘公告',
    source_name: '齐鲁工业大学 · 招聘公告',
    source_url: 'https://qlu.example/gl-1',
    duplicate_ids: ['ba54da580a077e75234a', '16fbbafb1c2dbee87a3d', 'c1cb8334a6824647bbd7'],
    listing_facts: {
      version: 1,
      source_names: ['山东师范大学 · 招聘公告', '山东第一医科大学 · 招聘公告', '青岛大学 · 招聘公告'],
    },
  });

  const primaryDetail: Job = fixtureJob({
    id: '8b2ad81270c384f7655c',
    company: '山东冠龙医疗用品有限公司',
    title: '山东冠龙医疗用品有限公司（冠龙医疗集团）面向我校招聘',
    source_name: '齐鲁工业大学 · 招聘公告',
    source_url: 'https://qlu.example/gl-1',
    body: '齐鲁工业大学版本正文',
    duplicate_ids: ['ba54da580a077e75234a'],
    duplicate_sources: [
      {
        id: 'ba54da580a077e75234a',
        source_name: '山东师范大学 · 招聘公告',
        title: '山东师范大学 · 招聘公告',
        announcement_title: '山东冠龙面向我校招聘（山师）',
        url: 'https://sdnu.example/gl-2',
        published_at: '2026-11-25',
        facts: { body: '山师版本正文' },
      },
    ],
  });

  const siblingDetail: Job = fixtureJob({
    id: '16fbbafb1c2dbee87a3d',
    company: '山东冠龙医疗用品有限公司',
    title: '山东冠龙医疗用品有限公司（冠龙医疗集团）2026/2027届校园招聘公告',
    source_name: '山东第一医科大学 · 招聘公告',
    source_url: 'https://sdfmu.example/gl-3',
    published_at: '2026-11-25',
    body: '山一大版本正文',
    duplicate_ids: ['c1cb8334a6824647bbd7'],
    duplicate_sources: [
      {
        id: 'c1cb8334a6824647bbd7',
        source_name: '青岛大学 · 招聘公告',
        title: '青岛大学 · 招聘公告',
        announcement_title: '山东冠龙（青大专版）2026/2027届校园招聘公告',
        url: 'https://qdu.example/gl-4',
        published_at: '2026-11-24',
        application_url: 'https://apply.guanlong.example/qdu',
        facts: { body: '青大版本完整正文' },
      },
    ],
  });

  const missing = findMissingSiblingIds(browseJob, primaryDetail);
  assert.deepEqual(missing, ['16fbbafb1c2dbee87a3d', 'c1cb8334a6824647bbd7']);

  const hydrated = mergeDetailRecords(browseJob, primaryDetail, [siblingDetail]);
  assert.equal(hydrated.title, '山东冠龙医疗用品有限公司（冠龙医疗集团）2026/2027届校园招聘公告');

  const channels = extractJobChannels(hydrated);
  assert.equal(channels.length, 4);
  assert.deepEqual(
    channels.map((c) => c.sourceName),
    [
      '齐鲁工业大学 · 招聘公告',
      '山东师范大学 · 招聘公告',
      '山东第一医科大学 · 招聘公告',
      '青岛大学 · 招聘公告',
    ],
  );
  assert.equal(channels[2].body, '山一大版本正文');
  assert.equal(channels[3].title, '山东冠龙（青大专版）2026/2027届校园招聘公告');
  assert.equal(channels[3].body, '青大版本完整正文');

  // Switching to Qingdao University channel projects its URL/title/body without mutating canonical id.
  const switched = applyActiveChannel(hydrated, 'https://qdu.example/gl-4');
  assert.equal(switched.activeChannel.isPrimary, false);
  assert.equal(switched.jobView.id, hydrated.id);
  assert.equal(switched.jobView.source_name, '青岛大学 · 招聘公告');
  assert.equal(switched.jobView.source_url, 'https://qdu.example/gl-4');
  assert.equal(switched.jobView.application_url, 'https://apply.guanlong.example/qdu');
  assert.equal(switched.jobView.body, '青大版本完整正文');
  assert.equal(hydrated.source_url, 'https://qlu.example/gl-1');
});

void test('extractJobChannels falls back to preview source names before detail shard loads', () => {
  const browseOnly: Job = fixtureJob({
    id: 'browse-1',
    source_name: '齐鲁工业大学 · 招聘公告',
    source_url: 'https://qlu.example/1',
    duplicate_sources: undefined,
    listing_facts: {
      version: 1,
      source_names: ['青岛大学 · 招聘公告', '烟台大学 · 招聘公告'],
    },
  });

  const channels = extractJobChannels(browseOnly);
  assert.equal(channels.length, 3);
  assert.equal(channels[0].isPrimary, true);
  assert.equal(channels[0].previewOnly, undefined);
  assert.equal(channels[1].previewOnly, true);
  assert.equal(channels[1].sourceName, '青岛大学 · 招聘公告');
  assert.equal(channels[2].previewOnly, true);
  assert.equal(channels[2].sourceName, '烟台大学 · 招聘公告');

  // Selecting a preview-only entry safely stays on primary until detail URLs hydrate.
  const unchanged = applyActiveChannel(browseOnly, channels[1].key);
  assert.equal(unchanged.activeChannel.isPrimary, true);
  assert.equal(unchanged.jobView.source_url, 'https://qlu.example/1');
});

void test('extractJobChannels collapses repeat postings from the same university portal into one distinct channel', () => {
  const repeatedBrowse: Job = fixtureJob({
    id: 'gl-browse',
    source_name: '齐鲁工业大学 · 招聘公告',
    source_url: 'https://qlu.example/27444',
    duplicate_sources: undefined,
    listing_facts: {
      version: 1,
      source_names: [
        '齐鲁工业大学 · 招聘公告',
        '鲁东大学 · 招聘公告',
        '鲁东大学 · 招聘公告',
        '青岛大学 · 招聘公告',
        '青岛大学 · 招聘公告',
      ],
    },
  });
  const previewChannels = extractJobChannels(repeatedBrowse);
  assert.deepEqual(
    previewChannels.map((c) => c.sourceName),
    ['齐鲁工业大学 · 招聘公告', '鲁东大学 · 招聘公告', '青岛大学 · 招聘公告'],
  );

  const repeatedDetail: Job = fixtureJob({
    id: 'gl-detail',
    source_name: '齐鲁工业大学 · 招聘公告',
    source_url: 'https://qlu.example/27444',
    title: '山东冠龙2026/2027届校园招聘公告',
    body: '齐鲁工业大学正文',
    duplicate_sources: [
      {
        source_name: '齐鲁工业大学 · 招聘公告',
        title: '齐鲁工业大学 · 招聘公告',
        announcement_title: '山东冠龙面向我校招聘',
        url: 'https://qlu.example/27480',
        published_at: '2026-11-25',
      },
      {
        source_name: '青岛大学 · 招聘公告',
        title: '青岛大学 · 招聘公告',
        announcement_title: '山东冠龙2026/2027届校园招聘公告',
        url: 'https://qdu.example/27471',
        published_at: '2026-11-25',
        facts: { body: '青大旧版' },
      },
      {
        source_name: '青岛大学 · 招聘公告',
        title: '青岛大学 · 招聘公告',
        announcement_title: '山东冠龙2026/2027届校园招聘公告',
        url: 'https://qdu.example/27522',
        published_at: '2026-11-25',
        facts: { body: '青大更完整新版正文' },
      },
    ],
  });
  const detailChannels = extractJobChannels(repeatedDetail);
  assert.deepEqual(
    detailChannels.map((c) => c.sourceName),
    ['齐鲁工业大学 · 招聘公告', '青岛大学 · 招聘公告'],
  );
  assert.equal(detailChannels[0].postCount, 2);
  assert.equal(detailChannels[1].url, 'https://qdu.example/27522');
  assert.equal(detailChannels[1].postCount, 2);

  // When a single school accidentally double-posted with no other school, collapse to 1 channel.
  const singleSchoolDup: Job = fixtureJob({
    id: 'single-dup',
    source_name: '鲁东大学 · 招聘公告',
    source_url: 'https://ldu.example/1',
    duplicate_sources: [
      { source_name: '鲁东大学 · 招聘公告', title: '鲁东大学 · 招聘公告', url: 'https://ldu.example/2' },
    ],
  });
  assert.equal(extractJobChannels(singleSchoolDup).length, 1);

  // Official enterprise portals are NEVER demoted by SDUFE, while SDUFE still sorts first in the channel list.
  const enterpriseWithSdufe: Job = fixtureJob({
    id: 'with-sdufe',
    source_id: 'hisense-campus',
    source_name: '海信集团 · 校园招聘',
    source_url: 'https://hisense.zhiye.com/1',
    application_url: 'https://hisense.zhiye.com/apply/1',
    duplicate_sources: [
      { source_name: '青岛大学 · 招聘公告', title: '青岛大学 · 招聘公告', url: 'https://qdu.example/2' },
      { source_name: '山东财经大学 · 招聘公告', title: '山东财经大学 · 招聘公告', url: 'https://sdufe.example/3', facts: { body: '山财大原文' } },
      { source_name: '烟台大学 · 招聘公告', title: '烟台大学 · 招聘公告', url: 'https://ytu.example/4' },
    ],
  });
  const sdufeChannels = extractJobChannels(enterpriseWithSdufe);
  assert.deepEqual(
    sdufeChannels.map((c) => c.sourceName),
    ['山东财经大学 · 招聘公告', '海信集团 · 校园招聘', '青岛大学 · 招聘公告', '烟台大学 · 招聘公告'],
  );
  const defaultState = applyActiveChannel(enterpriseWithSdufe, null);
  assert.equal(defaultState.activeChannel.isPrimary, true);
  assert.equal(defaultState.activeChannel.sourceName, '海信集团 · 校园招聘');
  const switchedToSdufe = applyActiveChannel(enterpriseWithSdufe, 'https://sdufe.example/3');
  assert.equal(switchedToSdufe.activeChannel.sourceName, '山东财经大学 · 招聘公告');
  assert.equal(switchedToSdufe.jobView.body, '山财大原文');

  // Among peer university portals, mergeDetailRecords promotes 山东财经大学 as primary while keeping job.id stable.
  const peerUniBrowse: Job = fixtureJob({
    id: '2b9fe2f21996a367aa27',
    source_id: 'sdut-positions',
    source_name: '山东理工大学 · 具体岗位',
    source_url: 'https://school.gxjy.sdei.edu.cn/sdut/school/companyissueinfo/edit1/42929',
    kind: '具体岗位',
  });
  const peerUniDetail: Job = fixtureJob({
    id: '2b9fe2f21996a367aa27',
    source_id: 'sdut-positions',
    source_name: '山东理工大学 · 具体岗位',
    source_url: 'https://school.gxjy.sdei.edu.cn/sdut/school/companyissueinfo/edit1/42929',
    kind: '具体岗位',
    body: '山理工原文内容足够长以便测试正文保留策略'.repeat(6),
    duplicate_sources: [
      {
        source_name: '山东财经大学 · 具体岗位',
        title: '山东财经大学 · 具体岗位',
        url: 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/42929',
        published_at: '2026-11-25',
        facts: { body: '山财大原文内容足够长以便测试正文切换策略'.repeat(6) },
      },
    ],
  });
  const promoted = mergeDetailRecords(peerUniBrowse, peerUniDetail, []);
  assert.equal(promoted.id, '2b9fe2f21996a367aa27');
  assert.equal(promoted.source_id, 'jobsdufe-positions');
  assert.equal(promoted.source_name, '山东财经大学 · 具体岗位');
  assert.equal(promoted.source_url, 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/42929');
  assert.equal(promoted.duplicate_sources?.[0]?.source_name, '山东理工大学 · 具体岗位');
});
