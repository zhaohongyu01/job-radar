import { parseMajorTerms } from './job-major-matcher.ts';

export interface SearchSuggestion {
  hint: string;
  majorAction?: { label: string; major: string };
  aliasQueries?: { label: string; query: string }[];
}

interface SuggestionRule {
  triggers: readonly string[];
  hint: string;
  majorAction?: { label: string; major: string };
  aliasQueries?: readonly { label: string; query: string }[];
}

const RULES: readonly SuggestionRule[] = [
  {
    triggers: ['财务', '财会', '出纳', '会计', '审计', '税务', '总账', '核算'],
    hint: '字面搜索会漏掉不同叫法的财会岗，建议用专业筛选或兼看同义词：',
    majorAction: { label: '切到「财会/评估」专业筛选', major: '会计' },
    aliasQueries: [
      { label: '会计', query: '会计' },
      { label: '财务', query: '财务' },
      { label: '审计', query: '审计' },
      { label: '出纳', query: '出纳' },
      { label: '税务', query: '税务' },
    ],
  },
  {
    triggers: ['金融', '投行', '证券', '基金', '风控', '信贷', '理财'],
    hint: '金融类岗位命名分散，切到专业筛选可覆盖银行/券商/风控与财务岗：',
    majorAction: { label: '切到「金融/经济」专业筛选', major: '金融' },
    aliasQueries: [
      { label: '银行', query: '银行' },
      { label: '投融资', query: '投融资' },
      { label: '风控', query: '风控' },
    ],
  },
  {
    triggers: ['国网', '电网'],
    hint: '企业全称常用「国家电网 / 南方电网」：',
    aliasQueries: [
      { label: '国家电网', query: '国家电网' },
      { label: '南方电网', query: '南方电网' },
      { label: '电力', query: '电力' },
    ],
  },
  {
    triggers: ['四大'],
    hint: '公告多以事务所全称发布，可直接检索：',
    aliasQueries: [
      { label: '普华永道', query: '普华永道' },
      { label: '德勤', query: '德勤' },
      { label: '安永', query: '安永' },
      { label: '毕马威', query: '毕马威' },
    ],
  },
  {
    triggers: ['中建'],
    hint: '也可检索集团全称：',
    aliasQueries: [{ label: '中国建筑', query: '中国建筑' }],
  },
  {
    triggers: ['中铁'],
    hint: '也可检索集团全称：',
    aliasQueries: [
      { label: '中国中铁', query: '中国中铁' },
      { label: '中国铁建', query: '中国铁建' },
    ],
  },
  {
    triggers: ['中交'],
    hint: '也可检索集团全称：',
    aliasQueries: [{ label: '中国交建', query: '中国交建' }],
  },
  {
    triggers: ['中石化'],
    hint: '也可检索集团全称：',
    aliasQueries: [{ label: '中国石化', query: '中国石化' }],
  },
  {
    triggers: ['中石油'],
    hint: '也可检索集团全称：',
    aliasQueries: [{ label: '中国石油', query: '中国石油' }],
  },
  {
    triggers: ['中海油'],
    hint: '也可检索集团全称：',
    aliasQueries: [{ label: '中国海油', query: '中国海油' }],
  },
  {
    triggers: ['前端', '后端', '全栈', 'java', 'python', 'c++', '软件', '开发', '算法', 'ai', '大模型'],
    hint: '研发岗命名多样，切到专业筛选可覆盖完整计算机/软件可投池：',
    majorAction: { label: '切到「计算机/软件」专业筛选', major: '计算机' },
    aliasQueries: [
      { label: '软件开发', query: '软件开发' },
      { label: '算法', query: '算法' },
      { label: '研发工程师', query: '研发工程师' },
    ],
  },
  {
    triggers: ['嵌入式', '硬件', '芯片', 'ic', 'fpga', '通信'],
    hint: '硬件与通信岗常按大类招录：',
    majorAction: { label: '切到「电子/通信」专业筛选', major: '电子信息' },
    aliasQueries: [
      { label: '嵌入式', query: '嵌入式' },
      { label: '硬件工程师', query: '硬件工程师' },
    ],
  },
  {
    triggers: ['机械', '结构', '机电', '工艺'],
    hint: '制造类岗位可按专业大类覆盖，且支持多选兼看计算机/电气：',
    majorAction: { label: '切到「机械/制造」专业筛选', major: '机械' },
  },
  {
    triggers: ['电气', '自动化', 'plc', '电力'],
    hint: '电气自动化相关岗位可按专业大类覆盖：',
    majorAction: { label: '切到「电气/自动化」专业筛选', major: '电气' },
  },
  {
    triggers: ['土木', '造价', '施工', '建筑'],
    hint: '工程建设岗可按专业大类覆盖：',
    majorAction: { label: '切到「土木/建筑」专业筛选', major: '土木' },
  },
  {
    triggers: ['法务', '合规', '律师', '知识产权'],
    hint: '法律合规岗可按专业大类覆盖：',
    majorAction: { label: '切到「法学」专业筛选', major: '法学' },
    aliasQueries: [
      { label: '法务', query: '法务' },
      { label: '合规', query: '合规' },
    ],
  },
  {
    triggers: ['人力', 'hr', '行政', '管培', '管培生', '运营'],
    hint: '职能与管培岗可按专业大类覆盖：',
    majorAction: { label: '切到「管理/人力」专业筛选', major: '管理' },
    aliasQueries: [
      { label: '管培生', query: '管培生' },
      { label: '人力资源', query: '人力资源' },
    ],
  },
];

/**
 * Returns non-intrusive synonym/major suggestions for high-frequency search queries
 * without mutating the user's literal search results.
 */
export function getSearchSuggestion(rawQuery: string, activeMajor?: string): SearchSuggestion | null {
  const q = (rawQuery || '').trim().toLowerCase();
  if (!q || q.includes(' ')) return null;
  const matched = RULES.find((rule) => rule.triggers.includes(q));
  if (!matched) return null;

  const selectedMajors = new Set(parseMajorTerms(activeMajor || '').map((t) => t.toLowerCase()));
  const majorAction =
    matched.majorAction && !selectedMajors.has(matched.majorAction.major.toLowerCase())
      ? matched.majorAction
      : undefined;
  const aliasQueries = (matched.aliasQueries || []).filter(
    (item) => item.query.toLowerCase() !== q,
  );

  if (!majorAction && aliasQueries.length === 0) return null;
  return {
    hint: matched.hint,
    majorAction,
    aliasQueries: aliasQueries.length ? aliasQueries : undefined,
  };
}
