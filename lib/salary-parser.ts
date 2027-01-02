export type SalaryPeriod = 'month' | 'year' | 'day' | 'hour' | 'unknown' | 'suspect';

export interface ParsedSalaryMonthly {
  min: number;
  max: number;
  raw: string;
}

export interface ParsedSalaryFact {
  cleanTitle: string;
  /** Display badge for list cards; null when missing, negotiable, or suspicious low-monthly unit. */
  display: string | null;
  /** Comparable monthly RMB range for filtering/sorting; null for day/hour/unknown/suspect. */
  monthly: ParsedSalaryMonthly | null;
  period: SalaryPeriod;
  /** Suspicious raw salary text (e.g. "8-10 元/月") kept for DetailDrawer unit-check hint. */
  suspectRaw: string | null;
}

const TRAILING_NEGOTIABLE_RE = /(?:\r?\n|\s*[（(])面议[)）]?\s*$/;

// Title trailing salary MUST follow a structural boundary (newline, whitespace, or opening paren),
// never immediately after a letter or hyphen such as ATS job codes "-G23-016" or "B23-23".
const TITLE_SALARY_RANGE_RE =
  /([（(\n]|\s+[（(]?)((?:年薪|月薪|日薪|时薪)?\s*(\d+(?:\.\d+)?)\s*(k|K|万|w|W|元)?\s*[-~至–—]+\s*(\d+(?:\.\d+)?)\s*(k|K|万|w|W|元)?(?:\s*[*×·]\s*\d{1,2}\s*薪?)?(?:元)?(?:\s*\/\s*(?:小时|时|月|年|天|日))?(?:人民币)?)\s*([)）]?)\s*$/;

const TITLE_SALARY_ABOVE_RE =
  /([（(\n]|\s+[（(]?)((?:年薪|月薪|日薪|时薪)?\s*(\d+(?:\.\d+)?)\s*(k|K|万|w|W|元)?\s*(?:以上|及以上|\+)(?:\s*\/\s*(?:小时|时|月|年|天|日))?)\s*([)）]?)\s*$/;

// Excerpt structured salary field: supports "薪资：", "薪资待遇：", and SDEI "薪资状况：\n..."
const EXCERPT_SALARY_FIELD_RE =
  /薪资(?:待遇|状况)?\s*[:：]\s*(?:\r?\n\s*)?([^\n,，;；]{1,52})/;

const FOREIGN_CURRENCY_RE = /美元|港币|欧元|日元|英镑|\b(?:USD|HKD|EUR|JPY|GBP)\b/i;
const DAY_PERIOD_RE = /\/\s*(?:天|日)|元\s*\/\s*(?:天|日)|日薪/;
const HOUR_PERIOD_RE = /\/\s*(?:小时|时)|元\s*\/\s*(?:小时|时)|时薪/;
const MONTH_PERIOD_RE = /\/\s*月|月薪|每月/;
const YEAR_PERIOD_RE = /\/\s*年|年薪|每年/;

function salaryUnitMultiplier(unit: string): number {
  if (unit === '万' || unit === 'w' || unit === 'W') return 10000;
  if (unit === 'k' || unit === 'K') return 1000;
  return 1;
}

function isWanUnit(unit: string): boolean {
  return unit === '万' || unit === 'w' || unit === 'W';
}

function compactDisplay(expr: string): string {
  return expr
    .trim()
    .replace(/\s*\/\s*/g, '/')
    .replace(/(\d)\s+(元(?:\/(?:小时|时|月|年|天|日))?)/g, '$1$2')
    .replace(/\s*([-~至–—])\s*/g, '$1')
    .replace(/--+/g, '-')
    .replace(/\s*([*×·])\s*/g, '$1');
}

function isLikelyCalendarYearRange(rawNum1: number, rawNum2: number, unit1: string, unit2: string): boolean {
  if (unit1 || unit2) return false;
  if (rawNum1 >= 1990 && rawNum1 <= 2035 && rawNum2 >= 1990 && rawNum2 <= 2035) return true;
  if (rawNum1 >= 2010 && rawNum1 <= 2035 && rawNum2 < 100) return true;
  return false;
}

function hasLeadingZeroCode(s: string): boolean {
  return /^0\d+$/.test(s);
}

// A four-digit K amount or a four-digit 万 amount can be a repeated unit.
function suspectUnit(amount: number, unit: string): boolean {
  return amount >= 1000 && /^(?:[kKwW]|万)$/.test(unit);
}

function evaluateCandidate(
  expr: string,
  rawForFilter: string,
  context: string,
  fromTitle: boolean,
): Omit<ParsedSalaryFact, 'cleanTitle'> | null {
  const trimmed = expr.trim();
  if (!trimmed || !/\d/.test(trimmed)) return null;

  const fullContext = `${trimmed} ${context}`;

  // Reject calendar years like "2024-2025" or "2026-01" at title end
  if (fromTitle && /^(?:19|20)\d{2}\s*[-~至–—]/.test(trimmed) && !/[元万kKwW/]/.test(trimmed)) return null;

  const display = compactDisplay(trimmed);

  // Foreign currency -> display-only, never mix into RMB monthly filter
  if (FOREIGN_CURRENCY_RE.test(fullContext)) {
    return { display, monthly: null, period: 'unknown', suspectRaw: null };
  }

  // Daily / hourly -> clean display-only, excluded from monthly filter
  if (HOUR_PERIOD_RE.test(fullContext)) {
    return { display, monthly: null, period: 'hour', suspectRaw: null };
  }
  if (DAY_PERIOD_RE.test(fullContext)) {
    return { display, monthly: null, period: 'day', suspectRaw: null };
  }

  const hasExplicitMonthly = MONTH_PERIOD_RE.test(fullContext);
  const hasExplicitAnnual = YEAR_PERIOD_RE.test(fullContext);

  // 1. Range: num1 unit1? - num2 unit2?
  const rangeMatch = trimmed.match(
    /(\d+(?:\.\d+)?)\s*(k|K|万|w|W|元)?\s*[-~至–—]+\s*(\d+(?:\.\d+)?)\s*(k|K|万|w|W|元)?/,
  );
  if (rangeMatch) {
    if (hasLeadingZeroCode(rangeMatch[1]) || hasLeadingZeroCode(rangeMatch[3])) return null;
    const rawNum1 = Number.parseFloat(rangeMatch[1]);
    const unit1 = rangeMatch[2] || '';
    const rawNum2 = Number.parseFloat(rangeMatch[3]);
    const unit2 = rangeMatch[4] || '';
    if (!hasExplicitMonthly && isLikelyCalendarYearRange(rawNum1, rawNum2, unit1, unit2)) return null;

    const effUnit1 = unit1 || unit2;
    const effUnit2 = unit2 || unit1;
    if (suspectUnit(rawNum1, effUnit1) || suspectUnit(rawNum2, effUnit2)) {
      return { display: null, monthly: null, period: 'suspect', suspectRaw: display };
    }
    let val1 = rawNum1 * salaryUnitMultiplier(effUnit1);
    let val2 = rawNum2 * salaryUnitMultiplier(effUnit2);

    // Suspect low monthly unit: e.g. "8-10 元/月", "10-15 元/月", "25-45 元/月"
    // Do NOT guess "K"; hide misleading bare badge on cards and surface unit-check note in detail drawer.
    if (!hasExplicitAnnual && val2 < 1000 && (!effUnit1 || effUnit1 === '元')) {
      if (fromTitle && !hasExplicitMonthly) return null;
      return {
        display: null,
        monthly: null,
        period: 'suspect',
        suspectRaw: display,
      };
    }

    const isImplicitAnnualWan =
      !hasExplicitMonthly &&
      isWanUnit(effUnit1) &&
      isWanUnit(effUnit2) &&
      val1 >= 60000;
    const isImplicitAnnualK =
      !hasExplicitMonthly &&
      (effUnit1 === 'k' || effUnit1 === 'K') &&
      (effUnit2 === 'k' || effUnit2 === 'K') &&
      val1 >= 100000;
    const isAnnual = hasExplicitAnnual || isImplicitAnnualWan || isImplicitAnnualK;
    if (isAnnual) {
      val1 /= 12;
      val2 /= 12;
    }

    if (!Number.isFinite(val1) || !Number.isFinite(val2) || val1 <= 0 || val2 < 1000 || val1 > val2) {
      // Inverted / invalid range (e.g. 15k-8k/月)
      return { display: null, monthly: null, period: 'unknown', suspectRaw: null };
    }

    return {
      display,
      monthly: { min: Math.round(val1), max: Math.round(val2), raw: rawForFilter },
      period: isAnnual ? 'year' : 'month',
      suspectRaw: null,
    };
  }

  // 2. Lower-bound: num1 unit1? 以上 / 及以上 / +
  const aboveMatch = trimmed.match(/(\d+(?:\.\d+)?)\s*(k|K|万|w|W|元)?\s*(?:以上|及以上|\+)/);
  if (aboveMatch) {
    if (hasLeadingZeroCode(aboveMatch[1])) return null;
    const rawNum1 = Number.parseFloat(aboveMatch[1]);
    const unit1 = aboveMatch[2] || '';
    const isWan = isWanUnit(unit1);
    if (suspectUnit(rawNum1, unit1)) return { display: null, monthly: null, period: 'suspect', suspectRaw: display };
    let val1 = rawNum1 * salaryUnitMultiplier(unit1);
    const isAnnual =
      hasExplicitAnnual ||
      (isWan && !hasExplicitMonthly && rawNum1 >= 6) ||
      ((unit1 === 'k' || unit1 === 'K') && !hasExplicitMonthly && rawNum1 >= 100);
    if (isAnnual) val1 /= 12;

    if (!Number.isFinite(val1) || val1 < 1000) {
      if (!fromTitle && hasExplicitMonthly && val1 > 0 && val1 < 1000) {
        return { display: null, monthly: null, period: 'suspect', suspectRaw: display };
      }
      return null;
    }
    return {
      display,
      monthly: { min: Math.round(val1), max: Number.POSITIVE_INFINITY, raw: rawForFilter },
      period: isAnnual ? 'year' : 'month',
      suspectRaw: null,
    };
  }

  // 3. Single fixed pay (excerpt only, e.g. "4k", "5000", "6500元/月", "年薪20万")
  if (!fromTitle) {
    const singleMatch = trimmed.match(
      /^(?:年薪|月薪)?\s*(\d+(?:\.\d+)?)\s*(k|K|万|w|W|元)?(?:\s*[*×·]\s*\d{1,2}\s*薪?)?(?:\s*元)?(?:\s*\/\s*(?:月|年))?(?:\+提成|\+绩效|\+补助)?$/,
    );
    if (singleMatch && !hasLeadingZeroCode(singleMatch[1])) {
      const rawNum = Number.parseFloat(singleMatch[1]);
      const unit = singleMatch[2] || '';
      const isWan = isWanUnit(unit);
      if (suspectUnit(rawNum, unit)) return { display: null, monthly: null, period: 'suspect', suspectRaw: display };
      let val = rawNum * salaryUnitMultiplier(unit);
      const isAnnual =
        hasExplicitAnnual ||
        (isWan && !hasExplicitMonthly && rawNum >= 6) ||
        ((unit === 'k' || unit === 'K') && !hasExplicitMonthly && rawNum >= 100);
      if (isAnnual) val /= 12;

      if (!Number.isFinite(val) || val <= 0) return null;
      if (val < 1000) {
        if (hasExplicitMonthly) {
          return { display: null, monthly: null, period: 'suspect', suspectRaw: display };
        }
        return null;
      }
      // Bare huge single integer without unit or period (e.g. "100000", "200000") is ambiguous
      // between annual and monthly; keep it out of monthly filter and flag for manual check.
      if (!unit && !hasExplicitMonthly && !hasExplicitAnnual && val > 50000) {
        return { display: null, monthly: null, period: 'suspect', suspectRaw: display };
      }
      return {
        display,
        monthly: { min: Math.round(val), max: Math.round(val), raw: rawForFilter },
        period: isAnnual ? 'year' : 'month',
        suspectRaw: null,
      };
    }
  }

  return null;
}

function extractExcerptCandidate(rawField: string): { expr: string; rawForFilter: string } | null {
  const trimmed = rawField.trim();
  if (!trimmed || !/\d/.test(trimmed)) return null;
  if (/^(?:面议|薪资面议|面谈|待定)/.test(trimmed)) return null;

  // Match the leading salary token (supports prefix "年薪"/"月薪", spaces around "-" and "元/天",
  // and trailing "*14" / "·13薪" / "+提成").
  const exprMatch = trimmed.match(
    /^(?:(?:年薪|月薪|日薪|时薪)\s*)?\d+(?:\.\d+)?\s*(?:[kK万wW元])?(?:\s*(?:[-~至–—]+\s*\d+(?:\.\d+)?\s*(?:[kK万wW元])?|以上|及以上|\+(?:提成|绩效|补助)?))?(?:\s*[*×·]\s*\d{1,2}\s*薪?)?(?:\s*元)?(?:\s*\/\s*(?:小时|时|月|年|天|日))?/,
  );
  if (!exprMatch || !exprMatch[0]) return null;
  const expr = exprMatch[0].trim();
  if (expr.length > 32) return null;

  // Preserve the numeric range token for monthly.raw compatibility with existing consumers/tests.
  const filterMatch =
    expr.match(/\d+(?:\.\d+)?\s*[kK万wW元]?\s*[-~至–—]+\s*\d+(?:\.\d+)?\s*[kK万wW元]?/) ||
    expr.match(/\d+(?:\.\d+)?\s*[kK万wW元]?\s*(?:以上|及以上|\+)/) ||
    expr.match(/\d+(?:\.\d+)?\s*[kK万wW元]?/);
  const rawForFilter = (filterMatch?.[0] || expr).trim();
  return { expr, rawForFilter };
}

export function parseSalaryFromText(rawTitle: string, excerpt = ''): ParsedSalaryFact {
  let cleanTitle = rawTitle || '';
  if (TRAILING_NEGOTIABLE_RE.test(cleanTitle)) {
    cleanTitle = cleanTitle.replace(TRAILING_NEGOTIABLE_RE, '').trim();
  }

  // 1. Check trailing salary in title
  const rangeHit = cleanTitle.match(TITLE_SALARY_RANGE_RE);
  if (rangeHit) {
    const [, leading, expr, , unit1, , unit2, closing] = rangeHit;
    const hasOpenParen = /[（(]/.test(leading);
    const hasCloseParen = /[)）]/.test(closing);
    const rawForFilter =
      hasOpenParen && hasCloseParen ? `${leading.trim()}${expr.trim()}${closing.trim()}` : expr.trim();
    // Require either an explicit unit/period or plausible RMB range (>=1000) so title suffixes never false-match
    const hasUnitOrPeriod = Boolean(
      unit1 || unit2 || MONTH_PERIOD_RE.test(expr) || YEAR_PERIOD_RE.test(expr) || DAY_PERIOD_RE.test(expr) || HOUR_PERIOD_RE.test(expr),
    );
    const evaluated = evaluateCandidate(expr, rawForFilter, expr, true);
    if (evaluated && (evaluated.monthly !== null || hasUnitOrPeriod && (evaluated.display || evaluated.suspectRaw))) {
      const stripped = cleanTitle.replace(TITLE_SALARY_RANGE_RE, '').trim();
      return { cleanTitle: stripped || rawTitle, ...evaluated };
    }
  }

  const aboveHit = cleanTitle.match(TITLE_SALARY_ABOVE_RE);
  if (aboveHit) {
    const [, leading, expr, , , closing] = aboveHit;
    const hasOpenParen = /[（(]/.test(leading);
    const hasCloseParen = /[)）]/.test(closing);
    const rawForFilter =
      hasOpenParen && hasCloseParen ? `${leading.trim()}${expr.trim()}${closing.trim()}` : expr.trim();
    const evaluated = evaluateCandidate(expr, rawForFilter, expr, true);
    if (evaluated && (evaluated.monthly !== null || evaluated.display || evaluated.suspectRaw)) {
      const stripped = cleanTitle.replace(TITLE_SALARY_ABOVE_RE, '').trim();
      return { cleanTitle: stripped || rawTitle, ...evaluated };
    }
  }

  // 2. Check structured salary field in excerpt ("薪资：", "薪资待遇：", "薪资状况：\n")
  if (excerpt) {
    const fieldMatch = excerpt.match(EXCERPT_SALARY_FIELD_RE);
    if (fieldMatch && fieldMatch[1]) {
      const candidate = extractExcerptCandidate(fieldMatch[1]);
      if (candidate) {
        const evaluated = evaluateCandidate(candidate.expr, candidate.rawForFilter, fieldMatch[1], false);
        if (evaluated) {
          return { cleanTitle: cleanTitle || rawTitle, ...evaluated };
        }
      }
    }
  }

  return {
    cleanTitle: cleanTitle || rawTitle,
    display: null,
    monthly: null,
    period: 'unknown',
    suspectRaw: null,
  };
}
