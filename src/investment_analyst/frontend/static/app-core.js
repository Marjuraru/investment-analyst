"use strict";

const LOCALE = "es-PE";
const DEFAULT_TIME_ZONE = "America/Lima";
const NEW_YORK_TIME_ZONE = "America/New_York";
const MARKET_CLOCK_REFRESH_MS = 60_000;
const OVERVIEW_REFRESH_MS = 30_000;
const OVERVIEW_MAX_BACKOFF_MS = 5 * 60_000;
const NYSE_CORE_OPEN_MINUTES = 9 * 60 + 30;
const NYSE_CORE_CLOSE_MINUTES = 16 * 60;
const SVG_NAMESPACE = "http://www.w3.org/2000/svg";
const THEME_STORAGE_KEY = "investment-analyst-theme-v1";
const CHART_SETTINGS_STORAGE_KEY = "investment-analyst-chart-settings-v1";
const VIEW_CONTEXT_STORAGE_KEY = "investment-analyst-view-context-v1";
const VIEW_CONTEXT_PREVIEW_PREFIX = "investment-analyst-view-preview-v1:";
const VIEW_CONTEXT_PREVIEW_SCHEMA_VERSION = "local-view-preview-v2";
const VIEW_CONTEXT_MAX_ENTRIES = 8;
const VIEW_CONTEXT_MAX_BYTES = 2 * 1024 * 1024;
const VIEW_CONTEXT_PREVIEW_MAX_ENTRIES = 5;
const VIEW_CONTEXT_PREVIEW_MAX_BYTES = 1536 * 1024;
const VIEW_CONTEXT_PREVIEW_TOTAL_MAX_BYTES = 2 * 1024 * 1024;
const NAVIGATION_REVALIDATION_WINDOW_MS = 60_000;

const apiInFlightRequests = new Map();
let currentWorkspaceId = null;
let readRuntimeGeneration = null;
let viewPreviewSequence = 0;

// Every rendered color, including JS-driven SVG strokes, resolves from the
// tokens declared once in tokens.css: no color literal lives in this file.
function designToken(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

// Categorical/decorative: --compare-series-1..5 (read here) and
// --series-sma-5/20/50 below stay outside UI-3's warm-canvas repalette on
// purpose. They exist to stay mutually DISTINGUISHABLE from each other on
// the same chart; collapsing five comparison lines or three SMA windows
// into shades of one warm hue would destroy the exact legibility they
// exist for. --series-close is not exempt -- it is the single primary
// price line, so it carries the warm accent language like every other
// singular UI accent.
const COMPARISON_PALETTE = Object.freeze([
  "--compare-series-1",
  "--compare-series-2",
  "--compare-series-3",
  "--compare-series-4",
  "--compare-series-5",
].map(designToken));

const DEFAULT_CHART_SETTINGS = Object.freeze({
  shortWindow: 5,
  longWindow: 20,
  thirdWindow: 50,
  bollingerWindow: 20,
  bollingerMultiplier: "2",
  priceScale: "linear",
  chartType: "candlestick",
  interval: "auto",
});

// The three default SMA line colors resolve to whichever theme is active
// when they are read, so they must be captured only after initializeTheme()
// restores the persisted theme -- not at module load, when <html> still
// carries only its static data-theme="dark" default. captureDefaultSmaColors()
// is called from initialize() right after initializeTheme(); until then this
// holds a throwaway pre-theme snapshot that initializeChartSettings() always
// overwrites before anything is rendered.
let DEFAULT_SMA_COLORS = {
  shortColor: designToken("--series-sma-5"),
  longColor: designToken("--series-sma-20"),
  thirdColor: designToken("--series-sma-50"),
};

const SMA_COLOR_PROPERTY_NAMES = Object.freeze(["--series-sma-5", "--series-sma-20", "--series-sma-50"]);

// applyChartSettings() below pins each of these three custom properties as
// an INLINE style on <html> so the chart SVG (which reads them via
// var(--series-sma-N)) responds immediately to a settings change. That
// inline value has higher cascade specificity than tokens.css's
// :root[data-theme] rule, so a naive getComputedStyle() read here would
// see the last-applied color -- default or customized, old theme or new
// -- instead of the active theme's own value. Temporarily clearing the
// inline override, reading the resulting pure cascade value, then
// restoring whatever was there is the only way to read "what this theme
// actually declares" independently of chart-settings history.
function captureDefaultSmaColors() {
  const inlineStyle = document.documentElement.style;
  const savedInlineValues = SMA_COLOR_PROPERTY_NAMES.map((name) => inlineStyle.getPropertyValue(name));
  for (const name of SMA_COLOR_PROPERTY_NAMES) inlineStyle.removeProperty(name);
  DEFAULT_SMA_COLORS = {
    shortColor: designToken("--series-sma-5"),
    longColor: designToken("--series-sma-20"),
    thirdColor: designToken("--series-sma-50"),
  };
  SMA_COLOR_PROPERTY_NAMES.forEach((name, index) => {
    if (savedInlineValues[index]) inlineStyle.setProperty(name, savedInlineValues[index]);
  });
}

const CHART_WIDTH = 1000;
const CHART_HEIGHT = 360;
const CHART_LAYOUT = Object.freeze({
  left: 70,
  right: 24,
  top: 16,
  priceBottom: 235,
  volumeTop: 271,
  bottom: 333,
});
const MINIMUM_CHART_VIEW_POINTS = 8;
const FUNDAMENTAL_CHART_WIDTH = 900;
const FUNDAMENTAL_CHART_HEIGHT = 330;
const FUNDAMENTAL_CHART_LAYOUT = Object.freeze({
  left: 66,
  right: 20,
  top: 24,
  bottom: 276,
});
const MARKET_CLOCK_DEFINITIONS = Object.freeze([
  Object.freeze({
    timeElementId: "new-york-clock",
    dateElementId: "new-york-clock-date",
    timeZone: NEW_YORK_TIME_ZONE,
  }),
]);
const MARKET_CLOCK_FORMATTERS = new Map(
  MARKET_CLOCK_DEFINITIONS.map((definition) => [
    definition.timeZone,
    Object.freeze({
      time: new Intl.DateTimeFormat(LOCALE, {
        timeZone: definition.timeZone,
        hour: "2-digit",
        minute: "2-digit",
        hourCycle: "h23",
      }),
      date: new Intl.DateTimeFormat(LOCALE, {
        timeZone: definition.timeZone,
        weekday: "long",
        day: "2-digit",
        month: "long",
      }),
    }),
  ]),
);
const NEW_YORK_SESSION_PARTS_FORMATTER = new Intl.DateTimeFormat("en-US", {
  timeZone: NEW_YORK_TIME_ZONE,
  weekday: "short",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
const NYSE_SESSION_STATES = Object.freeze({
  weekend: Object.freeze({ label: "Fuera de sesión · fin de semana", tone: "neutral" }),
  before: Object.freeze({ label: "Antes de apertura regular", tone: "neutral" }),
  open: Object.freeze({ label: "Dentro de sesión regular", tone: "open" }),
  after: Object.freeze({ label: "Después del cierre regular", tone: "neutral" }),
});
const BVL_SESSION_PERIODS = Object.freeze({
  summer: Object.freeze({ open: 8 * 60 + 30, close: 14 * 60 + 50, label: "08:30–14:50" }),
  winter: Object.freeze({ open: 9 * 60 + 30, close: 15 * 60 + 50, label: "09:30–15:50" }),
});
const BVL_SESSION_STATES = Object.freeze({
  weekend: Object.freeze({ label: "Fuera de sesión · fin de semana", tone: "neutral" }),
  before: Object.freeze({ label: "Antes de apertura regular", tone: "neutral" }),
  open: Object.freeze({ label: "Dentro de sesión regular", tone: "open" }),
  after: Object.freeze({ label: "Después del cierre regular", tone: "neutral" }),
});
const LIMA_WEEKDAY_ORDER = Object.freeze(["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]);
const LIMA_DATE_PARTS_FORMATTER = new Intl.DateTimeFormat("en-US", {
  timeZone: DEFAULT_TIME_ZONE,
  weekday: "short",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

const MARKET_CHART_PERIOD_BY_INTERVAL = Object.freeze({
  auto: "1y",
  "1d": "1y",
  "1w": "5y",
  "1mo": "max",
});
const DAILY_MARKET_INTERVALS = Object.freeze([
  Object.freeze({ value: "auto", label: "Automático · último año" }),
  Object.freeze({ value: "1d", label: "1 día · último año" }),
  Object.freeze({ value: "1w", label: "1 semana · últimos 5 años" }),
  Object.freeze({ value: "1mo", label: "1 mes · historial completo" }),
]);
const BTC_INTRADAY_INTERVALS = Object.freeze([
  Object.freeze({ value: "1m", label: "1 min · últimas 24 h" }),
  Object.freeze({ value: "5m", label: "5 min · últimas 24 h" }),
  Object.freeze({ value: "15m", label: "15 min · últimas 24 h" }),
  Object.freeze({ value: "30m", label: "30 min · últimas 24 h" }),
  Object.freeze({ value: "45m", label: "45 min · últimas 24 h" }),
  Object.freeze({ value: "1h", label: "1 hora · últimas 24 h" }),
  Object.freeze({ value: "2h", label: "2 horas · últimas 24 h" }),
  Object.freeze({ value: "4h", label: "4 horas · últimas 24 h" }),
  Object.freeze({ value: "5h", label: "5 horas · últimas 24 h" }),
]);
const BTC_INTRADAY_INTERVAL_VALUES = new Set(
  BTC_INTRADAY_INTERVALS.map((interval) => interval.value),
);
const MARKET_CHART_PERIOD_LABELS = Object.freeze({
  "1y": "Último año",
  "5y": "Últimos cinco años",
  max: "Historial completo",
  "24h": "Últimas 24 horas",
});
let marketAssets = Object.freeze({});
let assetPreferencesSnapshot = null;
let marketComparisonRequestSequence = 0;
let reviewCandidateItems = [];
let reviewAlertItems = [];
let reviewSelection = null;
let reviewSelectionMissing = false;
const PROGRESSIVE_COLLECTION_PAGE_SIZE = 10;
let assetPreferencesVisibleCount = PROGRESSIVE_COLLECTION_PAGE_SIZE;

function progressiveCollectionVisibleCount(total, requestedCount = PROGRESSIVE_COLLECTION_PAGE_SIZE, selectedIndex = -1) {
  const normalizedTotal = Math.max(0, Number(total) || 0);
  if (normalizedTotal === 0) return 0;
  const requested = Math.max(
    PROGRESSIVE_COLLECTION_PAGE_SIZE,
    Number(requestedCount) || PROGRESSIVE_COLLECTION_PAGE_SIZE,
  );
  const selectedCount = selectedIndex >= 0
    ? Math.ceil((selectedIndex + 1) / PROGRESSIVE_COLLECTION_PAGE_SIZE) * PROGRESSIVE_COLLECTION_PAGE_SIZE
    : PROGRESSIVE_COLLECTION_PAGE_SIZE;
  return Math.min(normalizedTotal, Math.max(requested, selectedCount));
}

function renderProgressiveCollectionControls(
  statusTarget,
  controlsTarget,
  total,
  visibleCount,
  { onMore, onLess, label = "elementos" } = {},
) {
  const normalizedTotal = Math.max(0, Number(total) || 0);
  const normalizedVisible = Math.min(
    normalizedTotal,
    Math.max(0, Number(visibleCount) || 0),
  );
  statusTarget.textContent =
    `Mostrando ${formatInteger(normalizedVisible)} de ${formatInteger(normalizedTotal)} ${label}`;
  controlsTarget.replaceChildren();
  if (normalizedTotal <= PROGRESSIVE_COLLECTION_PAGE_SIZE) return;
  if (normalizedVisible < normalizedTotal && onMore) {
    const more = createElement(
      "button",
      "button secondary compact progressive-collection-more",
      `Mostrar ${PROGRESSIVE_COLLECTION_PAGE_SIZE} más`,
    );
    more.type = "button";
    more.addEventListener("click", onMore);
    controlsTarget.append(more);
  }
  if (normalizedVisible > PROGRESSIVE_COLLECTION_PAGE_SIZE && onLess) {
    const less = createElement(
      "button",
      "button secondary compact progressive-collection-less",
      "Mostrar menos",
    );
    less.type = "button";
    less.addEventListener("click", onLess);
    controlsTarget.append(less);
  }
}

const MARKET_RESOLUTION_PRESENTATION = Object.freeze({
  daily: Object.freeze({ singular: "día", plural: "días", adjective: "diarios" }),
  weekly: Object.freeze({ singular: "semana", plural: "semanas", adjective: "semanales" }),
  monthly: Object.freeze({ singular: "mes", plural: "meses", adjective: "mensuales" }),
  "1m": Object.freeze({ singular: "minuto", plural: "minutos", adjective: "de 1 minuto" }),
  "5m": Object.freeze({ singular: "intervalo", plural: "intervalos", adjective: "de 5 minutos" }),
  "15m": Object.freeze({ singular: "intervalo", plural: "intervalos", adjective: "de 15 minutos" }),
  "30m": Object.freeze({ singular: "intervalo", plural: "intervalos", adjective: "de 30 minutos" }),
  "45m": Object.freeze({ singular: "intervalo", plural: "intervalos", adjective: "de 45 minutos" }),
  "1h": Object.freeze({ singular: "hora", plural: "horas", adjective: "de 1 hora" }),
  "2h": Object.freeze({ singular: "intervalo", plural: "intervalos", adjective: "de 2 horas" }),
  "4h": Object.freeze({ singular: "intervalo", plural: "intervalos", adjective: "de 4 horas" }),
  "5h": Object.freeze({ singular: "intervalo", plural: "intervalos", adjective: "de 5 horas" }),
});

const STATUS_LABELS = Object.freeze({
  ready: "Listo",
  incomplete: "Incompleto",
  running: "En ejecución",
  degraded: "Requiere atención",
  succeeded: "Correcta",
  failed: "Fallida",
  skipped: "Omitida",
  complete: "Completo",
  partial: "Parcial",
  unavailable: "No disponible",
  available: "Disponible",
  not_found: "No encontrado",
  initial: "Inicial",
  incremental: "Incremental",
  already_current: "Ya estaba actualizado",
  backfill: "Ampliación histórica",
  full: "Rango completo",
  auto: "Automática",
});

const VERDICT_LABELS = Object.freeze({
  positive: "Positivo",
  neutral: "Neutral",
  negative: "Negativo",
  insufficient_data: "Datos insuficientes",
});

const QUALITY_LABELS = Object.freeze({
  valid: "Válida",
  delayed: "Con retraso",
  partial: "Parcial",
  suspect: "Requiere revisión",
});

const METRIC_PRESENTATION = Object.freeze({
  "market.history.relative_volume": Object.freeze({
    label: "Volumen relativo",
    kind: "multiple",
  }),
  "market.history.rolling_daily_volatility": Object.freeze({
    label: "Volatilidad diaria móvil",
    kind: "percentage",
  }),
  "market.history.simple_return_1d": Object.freeze({
    label: "Variación diaria",
    kind: "percentage",
  }),
  "market.history.sma": Object.freeze({
    label: "Media móvil simple (SMA)",
    kind: "currency",
  }),
  "fundamental.liabilities_to_assets": Object.freeze({
    label: "Pasivos sobre activos",
    kind: "percentage",
  }),
  "fundamental.liabilities_to_equity": Object.freeze({
    label: "Pasivos sobre patrimonio",
    kind: "multiple",
  }),
  "fundamental.net_income_yoy_change_rate": Object.freeze({
    label: "Variación interanual del resultado neto",
    kind: "percentage",
  }),
  "fundamental.net_margin": Object.freeze({
    label: "Margen neto",
    kind: "percentage",
  }),
  "fundamental.revenue_yoy_growth": Object.freeze({
    label: "Crecimiento interanual de ingresos",
    kind: "percentage",
  }),
});

const FUNDAMENTAL_RESEARCH_PRESENTATION = Object.freeze({
  "fundamental.research.asset_turnover": Object.freeze({
    label: "Rotación de activos",
    kind: "multiple",
  }),
  "fundamental.research.current_financial_debt": Object.freeze({
    label: "Deuda financiera corriente",
    kind: "currency",
  }),
  "fundamental.research.current_financial_debt_share": Object.freeze({
    label: "Vencimiento corriente / deuda",
    kind: "percentage",
  }),
  "fundamental.research.diluted_eps": Object.freeze({
    label: "EPS diluido",
    kind: "currency_per_share",
  }),
  "fundamental.research.revenue_per_diluted_share": Object.freeze({
    label: "Ingresos / acción diluida",
    kind: "currency_per_share",
  }),
  "fundamental.research.free_cash_flow_per_diluted_share": Object.freeze({
    label: "FCF / acción diluida",
    kind: "currency_per_share",
  }),
  "fundamental.research.diluted_shares": Object.freeze({
    label: "Acciones diluidas promedio",
    kind: "shares",
  }),
  "fundamental.research.shares_outstanding": Object.freeze({
    label: "Acciones en circulación",
    kind: "shares",
  }),
  "fundamental.research.effective_tax_rate": Object.freeze({
    label: "Tasa fiscal efectiva",
    kind: "percentage",
  }),
  "fundamental.research.financial_debt": Object.freeze({
    label: "Deuda financiera",
    kind: "currency",
  }),
  "fundamental.research.financial_debt_to_assets": Object.freeze({
    label: "Deuda financiera / activos",
    kind: "percentage",
  }),
  "fundamental.research.financial_debt_to_equity": Object.freeze({
    label: "Deuda financiera / patrimonio",
    kind: "multiple",
  }),
  "fundamental.research.financial_debt_to_free_cash_flow": Object.freeze({
    label: "Deuda financiera / FCF",
    kind: "multiple",
  }),
  "fundamental.research.fixed_asset_turnover": Object.freeze({
    label: "Rotación de activos fijos",
    kind: "multiple",
  }),
  "fundamental.research.gross_margin": Object.freeze({
    label: "Margen bruto",
    kind: "percentage",
  }),
  "fundamental.research.operating_margin": Object.freeze({
    label: "Margen operativo",
    kind: "percentage",
  }),
  "fundamental.research.net_margin": Object.freeze({
    label: "Margen neto",
    kind: "percentage",
  }),
  "fundamental.research.operating_cash_flow_margin": Object.freeze({
    label: "Margen de flujo operativo",
    kind: "percentage",
  }),
  "fundamental.research.free_cash_flow_margin": Object.freeze({
    label: "Margen de FCF",
    kind: "percentage",
  }),
  "fundamental.research.operating_cash_flow_to_net_income": Object.freeze({
    label: "Flujo operativo / beneficio neto",
    kind: "multiple",
  }),
  "fundamental.research.free_cash_flow_to_net_income": Object.freeze({
    label: "FCF / beneficio neto",
    kind: "multiple",
  }),
  "fundamental.research.free_cash_flow": Object.freeze({
    label: "Flujo de caja libre",
    kind: "currency",
  }),
  "fundamental.research.capex_to_operating_cash_flow": Object.freeze({
    label: "Capex / flujo operativo",
    kind: "percentage",
  }),
  "fundamental.research.research_and_development_to_revenue": Object.freeze({
    label: "R&D / ingresos",
    kind: "percentage",
  }),
  "fundamental.research.selling_general_and_administrative_to_revenue": Object.freeze({
    label: "SG&A / ingresos",
    kind: "percentage",
  }),
  "fundamental.research.share_based_compensation_to_revenue": Object.freeze({
    label: "Stock-based compensation / ingresos",
    kind: "percentage",
  }),
  "fundamental.research.current_ratio": Object.freeze({
    label: "Current ratio",
    kind: "multiple",
  }),
  "fundamental.research.cash_ratio": Object.freeze({
    label: "Cash ratio",
    kind: "multiple",
  }),
  "fundamental.research.working_capital": Object.freeze({
    label: "Capital de trabajo",
    kind: "currency",
  }),
  "fundamental.research.net_liquid_assets": Object.freeze({
    label: "Activos líquidos netos",
    kind: "currency",
  }),
  "fundamental.research.interest_coverage": Object.freeze({
    label: "Cobertura de intereses",
    kind: "multiple",
  }),
  "fundamental.research.lease_liabilities": Object.freeze({
    label: "Pasivos por arrendamientos",
    kind: "currency",
  }),
  "fundamental.research.net_debt": Object.freeze({
    label: "Deuda financiera neta",
    kind: "currency",
  }),
  "fundamental.research.net_debt_to_free_cash_flow": Object.freeze({
    label: "Deuda neta / FCF",
    kind: "multiple",
  }),
  "fundamental.research.return_on_assets_ending_balance": Object.freeze({
    label: "Rentabilidad sobre activos",
    kind: "percentage",
  }),
  "fundamental.research.return_on_equity_ending_balance": Object.freeze({
    label: "Rentabilidad sobre patrimonio",
    kind: "percentage",
  }),
  "fundamental.research.return_on_invested_capital_ending_balance": Object.freeze({
    label: "ROIC aproximado",
    kind: "percentage",
  }),
  "fundamental.research.shareholder_distributions": Object.freeze({
    label: "Dividendos + recompras",
    kind: "currency",
  }),
  "fundamental.research.shareholder_distributions_to_free_cash_flow": Object.freeze({
    label: "Distribuciones / FCF",
    kind: "percentage",
  }),
  "fundamental.research.total_financial_obligations": Object.freeze({
    label: "Deuda + arrendamientos",
    kind: "currency",
  }),
});

const LIMITATION_TRANSLATIONS = new Map([
  [
    "Market and fundamental diagnostics remain independent; no combined score, verdict, confidence, quality, recommendation, or ranking is calculated.",
    "Los diagnósticos de mercado y fundamentales son independientes; no se calcula una puntuación, veredicto, confianza, calidad, recomendación ni clasificación combinada.",
  ],
  [
    "Apple market data uses Alpaca Market Data IEX daily bars with adjustment all; IEX is single-exchange coverage and is not consolidated SIP coverage.",
    "El mercado usa barras diarias de Alpaca Market Data IEX con ajuste total; IEX cubre un solo mercado y no equivale a SIP consolidado.",
  ],
  [
    "Apple fundamental data comes from official SEC EDGAR submissions and company facts.",
    "Los datos fundamentales de Apple provienen de Submissions y Company Facts oficiales de SEC EDGAR.",
  ],
  [
    "Diagnostic confidence describes evidence coverage under deterministic rules; it is not a calibrated probability.",
    "La confianza describe la cobertura de evidencia bajo reglas deterministas; no es una probabilidad calibrada.",
  ],
  [
    "This report is descriptive analytical output, not financial advice, and it does not execute operations.",
    "Este reporte es un análisis descriptivo, no constituye asesoramiento financiero y no ejecuta operaciones.",
  ],
]);

const ISSUE_TRANSLATIONS = new Map([
  ["no operational run has been recorded", "Todavía no existe una ejecución operativa registrada."],
  ["the latest operational run failed", "La última actualización operativa falló."],
  [
    "the latest run was interrupted before completion",
    "La última actualización fue interrumpida antes de terminar.",
  ],
  ["the latest scheduled attempt was interrupted", "La última ejecución programada fue interrumpida."],
  ["the latest scheduled attempt failed", "La última ejecución programada falló."],
  ["workspace storage directory is missing", "Falta el directorio de almacenamiento del espacio de datos."],
  ["workspace database is missing", "Falta la base de datos del espacio de datos."],
  ["raw storage directory is missing", "Falta el directorio de evidencia original."],
  ["Parquet export directory is missing", "Falta el directorio de exportación Parquet."],
]);

const ERROR_MESSAGES = Object.freeze({
  invalid_request: "La solicitud contiene datos inválidos. Revisa las fechas, la zona horaria y la frecuencia.",
  invalid_json: "La solicitud no pudo interpretarse correctamente.",
  query_failed: "No fue posible construir el análisis para el corte solicitado.",
  run_active: "Ya existe una actualización en curso para este espacio de datos.",
  rule_conflict: "La regla cambió desde que se abrió. Vuelve a cargarla antes de guardar.",
  asset_preferences_conflict:
    "La selección cambió desde que se abrió. Se recargó el estado vigente; revisa antes de guardar.",
  backtest_unavailable:
    "No hay evidencia point-in-time compatible para este replay en el activo seleccionado.",
  known_at_too_early:
    "El corte elegido es anterior a la evidencia de mercado recién obtenida.",
  market_refresh_failed: "No fue posible actualizar el activo desde su proveedor. Inténtalo nuevamente.",
  market_intraday_refresh_failed:
    "No fue posible actualizar las velas intradía de BTC-USD. Los datos diarios ya guardados no se pierden.",
  operational_error: "La operación local no está disponible. Revisa el estado del espacio de datos.",
  ml_report_not_found:
    "No se encontró un run sellado con ese identificador en la raíz de investigación configurada.",
  ml_report_conflict:
    "El artefacto ML no es compatible, está incompleto o cambió durante la lectura.",
  asset_incompatible:
    "El experimento registrado no admite este activo: sólo cubre el perfil cripto spot USD.",
  readiness_unavailable:
    "La preparación PIT no pudo proyectarse desde la evidencia local de este corte.",
  unexpected_error: "La interfaz local encontró un error inesperado.",
});

const byId = (id) => document.getElementById(id);
let operationalIssues = [];
let marketChartPayload = null;
let marketChartViewport = null;
let marketChartRenderFrame = null;
let marketChartDrag = null;
let selectedChartPoint = -1;
let selectedMarketAsset = null;
let renderedKnownAtCut = null;
let selectMarketAssetForNavigation = null;
const marketStartByAsset = new Map();
let selectedFundamentalFrequency = "quarterly";
let screeningRuleSnapshot = null;
let fundamentalTrendPayload = null;
let fundamentalResearchPayload = null;
let valuationPayload = null;
let valuationHistoryPayload = null;
let valuationHistoryVisibleCount = PROGRESSIVE_COLLECTION_PAGE_SIZE;
let valuationRulePayload = null;
let valuationFilingOptionsPayload = null;
let valuationFilingSelection = null;
let valuationFilingRequestSequence = 0;
let cryptoDerivativesPayload = null;
let cryptoDerivativesRequest = 0;
let fundamentalBusyCount = 0;
let reportPayload = null;
let listedCompanyReportRequest = 0;
let marketChartRequestSequence = 0;
let fundamentalTrendRequestSequence = 0;
let fundamentalResearchRequestSequence = 0;
let valuationRequestSequence = 0;
let activoBoardRequestSequence = 0;
let activeAssetAbortController = null;
const activeAssetSubtabKeys = new Map();
const ACTIVO_CONCURRENCY_MAX = 2;
const activoActiveSlots = new Set();
const activoWaitQueue = [];
const activeAssetContextState = {
  status: "idle",
  assetId: null,
  knownAt: "",
  subtab: null,
  requestKey: null,
  reason: null,
  message: null,
};
let boardDataReady = false;
const loadedBoardIds = new Set();
const INVESTOR_OVERVIEW_BATCH_SIZE = 10;
const INVESTOR_OVERVIEW_MAX_SNAPSHOT = 100;
const INVESTOR_OVERVIEW_MAX_BYTES = 2 * 1024 * 1024;
const ASSET_CLASS_LABELS = Object.freeze({
  equity: "Acción",
  etf: "ETF",
  crypto: "Cripto",
});

const INVESTOR_OVERVIEW_ABSENCE_REASONS = Object.freeze({
  market_not_configured: "Mercado no configurado",
  no_bar_in_window: "Sin barras elegibles para este corte/ventana",
  simple_return_1d_not_derived_for_selected_bar: "Sin barra previa para calcular variación diaria",
  asset_class_has_no_fundamentals: "Este tipo de activo no reporta fundamentales",
  fundamentals_not_configured: "Fundamentales no configurados",
  annual_frequency_not_supported: "Frecuencia anual no implementada para este emisor",
  no_annual_diagnostic_at_known_at: "Sin diagnóstico anual elegible al corte",
  annual_diagnostic_outside_window: "Diagnóstico anual fuera de la ventana consultada",
  diagnostic_insufficient_data: "Datos insuficientes para evaluar el diagnóstico",
  metric_not_in_selected_diagnostic: "Métrica no disponible en esta proyección sin diagnóstico anual elegible",
  asset_class_has_no_valuation: "La valoración corporativa no aplica a este activo",
  valuation_not_configured: "Valoración corporativa no configurada",
  asset_not_applicable: "No aplica al tipo de activo",
  share_basis_unavailable: "Base entre título y acción no disponible",
  security_unit_mismatch: "Unidad del título incompatible",
  corporate_action_basis_unavailable: "Base de acción corporativa no demostrable",
  price_unavailable: "Precio no disponible en el corte",
  price_ambiguous: "Revisión de precio ambigua",
  fundamentals_unavailable: "Ejercicio anual no disponible en el corte",
  fundamental_revision_ambiguous: "Revisión fundamental ambigua",
  period_mismatch: "Períodos incompatibles",
  source_mismatch: "Fuentes incompatibles",
  frequency_mismatch: "Frecuencias incompatibles",
  accounting_basis_mismatch: "Taxonomías contables incompatibles",
  currency_mismatch: "Monedas incompatibles; no se aplica FX",
  unit_mismatch: "Unidades financieras incompatibles",
  missing_input: "Falta un dato oficial requerido",
  invalid_denominator: "Denominador nulo, negativo o inválido",
  ebitda_unavailable: "D&A anual oficial compatible no disponible",
});
const investorOverviewState = {
  contextKey: null,
  knownAt: null,
  workspaceId: null,
  generation: null,
  catalogVersion: null,
  catalogSha256: null,
  windows: null,
  approxBytes: 0,
  needsRevalidation: false,
  assetFetchedAt: new Map(),
  assetByteSizes: new Map(),
  byAssetId: new Map(),
};

const NAVIGATION_INVALIDATION_MATRIX = Object.freeze({
  asset_select: Object.freeze({
    boards: Object.freeze(["activo", "tecnico"]),
    preserveBoards: Object.freeze(["mesa", "revisar", "cazatiburones", "sistema"]),
    clearsViewPreviews: false,
    clearsInvestorOverview: false,
  }),
  known_at_change: Object.freeze({
    boards: Object.freeze(["mesa", "activo", "tecnico", "revisar", "cazatiburones", "sistema"]),
    preserveBoards: Object.freeze([]),
    clearsViewPreviews: false,
    clearsInvestorOverview: true,
  }),
  workspace_change: Object.freeze({
    boards: Object.freeze(["mesa", "activo", "tecnico", "revisar", "cazatiburones", "sistema"]),
    preserveBoards: Object.freeze([]),
    clearsViewPreviews: true,
    clearsInvestorOverview: true,
  }),
  generation_change: Object.freeze({
    boards: Object.freeze(["mesa", "activo", "tecnico", "revisar", "cazatiburones", "sistema"]),
    preserveBoards: Object.freeze([]),
    clearsViewPreviews: true,
    clearsInvestorOverview: true,
  }),
  market_range_or_settings_change: Object.freeze({
    boards: Object.freeze([]),
    subtabs: Object.freeze(["mercado"]),
    clearsViewPreviews: false,
    clearsInvestorOverview: false,
  }),
  fundamental_frequency_change: Object.freeze({
    boards: Object.freeze([]),
    subtabs: Object.freeze(["fundamentales", "analisis"]),
    clearsViewPreviews: false,
    clearsInvestorOverview: false,
  }),
  valuation_date_or_filing_change: Object.freeze({
    boards: Object.freeze([]),
    subtabs: Object.freeze(["valoracion"]),
    clearsViewPreviews: false,
    clearsInvestorOverview: false,
  }),
  operation_success: Object.freeze({
    boards: Object.freeze(["activo", "revisar", "cazatiburones"]),
    revalidatesMesaImmediately: true,
    clearsViewPreviews: true,
    clearsInvestorOverview: false,
  }),
  operation_uncertain: Object.freeze({
    boards: Object.freeze(["activo", "revisar", "cazatiburones"]),
    revalidatesMesaImmediately: true,
    clearsViewPreviews: true,
    clearsInvestorOverview: false,
  }),
  preferences_change: Object.freeze({
    boards: Object.freeze([]),
    revalidatesMesaImmediately: true,
    clearsViewPreviews: false,
    clearsInvestorOverview: false,
  }),
});

function invalidateNavigationDependencies(eventType, detail = {}) {
  const rule = NAVIGATION_INVALIDATION_MATRIX[eventType];
  if (!rule) return;

  if (eventType === "asset_select") {
    loadedBoardIds.delete("activo");
    loadedBoardIds.delete("tecnico");
    activeAssetSubtabKeys.clear();
    activoBoardRequestSequence += 1;
    marketChartRequestSequence += 1;
    fundamentalTrendRequestSequence += 1;
    fundamentalResearchRequestSequence += 1;
    valuationRequestSequence += 1;
    listedCompanyReportRequest += 1;
    if (typeof cryptoDerivativesRequest === "number") cryptoDerivativesRequest += 1;
    if (typeof resetDailyMarketPatterns === "function") resetDailyMarketPatterns();
    if (typeof invalidateScreeningOutcomes === "function") invalidateScreeningOutcomes();
    if (typeof resetAnnualHorizons === "function") {
      resetAnnualHorizons({ clearAnchor: true, clearMetrics: true });
    }
    return;
  }

  if (
    eventType === "known_at_change"
    || eventType === "workspace_change"
    || eventType === "generation_change"
  ) {
    if (rule.clearsViewPreviews && typeof clearViewPreviews === "function") {
      clearViewPreviews();
    }
    if (typeof abortMesaInvestorRequests === "function") {
      abortMesaInvestorRequests();
    }
    if (typeof resetMesaNavigationContext === "function") {
      resetMesaNavigationContext();
    }
    resetInvestorOverviewCache();
    if (typeof clearActiveAssetContextSync === "function") {
      clearActiveAssetContextSync(
        typeof marketAssets === "object" && marketAssets && selectedMarketAsset
          ? marketAssets[selectedMarketAsset]
          : null,
      );
    }
    if (typeof invalidateValuationFilingSelection === "function") {
      invalidateValuationFilingSelection();
    }
    if (typeof resetMarketComparisonResults === "function") {
      resetMarketComparisonResults();
    }
    if (typeof resetCazatiburonesNavigationContext === "function") {
      resetCazatiburonesNavigationContext();
    }
    if (typeof invalidateDeferredBoardLoads === "function") {
      invalidateDeferredBoardLoads();
    }
    return;
  }

  if (eventType === "market_range_or_settings_change") {
    activeAssetSubtabKeys.delete("mercado");
    marketChartRequestSequence += 1;
    return;
  }

  if (eventType === "fundamental_frequency_change") {
    activeAssetSubtabKeys.delete("fundamentales");
    activeAssetSubtabKeys.delete("analisis");
    fundamentalTrendRequestSequence += 1;
    fundamentalResearchRequestSequence += 1;
    listedCompanyReportRequest += 1;
    if (typeof resetAnnualHorizons === "function") {
      resetAnnualHorizons({ clearAnchor: true });
    }
    return;
  }

  if (eventType === "valuation_date_or_filing_change") {
    activeAssetSubtabKeys.delete("valoracion");
    valuationRequestSequence += 1;
    if (typeof invalidateValuationFilingSelection === "function") {
      invalidateValuationFilingSelection();
    }
    return;
  }

  if (eventType === "preferences_change") {
    if (typeof markMesaForRevalidation === "function") {
      markMesaForRevalidation({ table: true, inboxes: false });
    }
    if (typeof renderMesaInvestorTable === "function" && loadedBoardIds.has("mesa")) {
      renderMesaInvestorTable({ updateInPlace: false });
    }
    return;
  }

  if (eventType === "operation_success" || eventType === "operation_uncertain") {
    const operation = String(detail?.operation || "").trim();
    if (rule.clearsViewPreviews && typeof clearViewPreviews === "function") {
      clearViewPreviews();
    }
    if (operation === "candidate_ack" || operation === "candidate_transition" || operation === "screening_rule") {
      loadedBoardIds.delete("revisar");
      if (typeof markMesaForRevalidation === "function") {
        markMesaForRevalidation({ table: false, inboxes: true, analyticalOnly: true });
      }
      return;
    }
    if (operation === "alert_transition") {
      loadedBoardIds.delete("revisar");
      return;
    }
    if (operation === "cazatiburones_ack") {
      loadedBoardIds.delete("cazatiburones");
      if (typeof markMesaForRevalidation === "function") {
        markMesaForRevalidation({ table: false, inboxes: true, cazatiburonesOnly: true });
      }
      return;
    }
    markInvestorOverviewForRevalidation();
    if (typeof markMesaForRevalidation === "function") {
      markMesaForRevalidation({ table: true, inboxes: true });
    }
    activeAssetSubtabKeys.clear();
    loadedBoardIds.delete("activo");
    loadedBoardIds.delete("revisar");
    loadedBoardIds.delete("cazatiburones");
  }
}

function createAbortError(message = "Consulta cancelada.") {
  const err = new Error(message);
  err.name = "AbortError";
  return err;
}

function setActiveAssetContextState(patch = {}) {
  Object.assign(activeAssetContextState, patch);
}

function translateAssetClass(assetClass) {
  const key = String(assetClass || "").trim().toLowerCase();
  return ASSET_CLASS_LABELS[key] || "Activo";
}

function translateOverviewAbsenceReason(reason) {
  if (!reason) return "";
  const code = String(reason).trim();
  if (!code) return "";
  return INVESTOR_OVERVIEW_ABSENCE_REASONS[code] || "Detalle no disponible";
}

function formatOverviewAbsenceDetail(reason) {
  const technicalCode = String(reason || "").trim();
  if (!technicalCode) return { label: "", technicalCode: "" };
  return {
    label: translateOverviewAbsenceReason(technicalCode),
    technicalCode,
  };
}

function formatKnownAtLabel(knownAt) {
  const raw = String(knownAt || "").trim();
  if (!raw) return "Sin corte";
  if (typeof formatInstant === "function") return formatInstant(raw);
  return raw;
}

function assetPreferenceFlags(assetId) {
  const target = String(assetId || "").trim();
  const rows = Array.isArray(assetPreferencesSnapshot?.assets) ? assetPreferencesSnapshot.assets : [];
  const match = target ? rows.find((item) => item && item.asset_id === target) : null;
  return {
    inWatchlist: Boolean(match?.watchlist),
    isFavorite: Boolean(match?.favorite),
    scheduledRefresh: Boolean(match?.effective_scheduled_refresh),
  };
}

function pruneAbortedActivoSlots() {
  for (const slot of [...activoActiveSlots]) {
    if (slot.signal?.aborted) activoActiveSlots.delete(slot);
  }
}

function drainActivoWaitQueue() {
  pruneAbortedActivoSlots();
  while (activoWaitQueue.length > 0 && activoActiveSlots.size < ACTIVO_CONCURRENCY_MAX) {
    const next = activoWaitQueue.shift();
    if (next && next.grant()) break;
  }
}

function acquireActivoFetchSlot({ signal } = {}) {
  if (signal?.aborted) throw createAbortError();
  pruneAbortedActivoSlots();
  if (activoActiveSlots.size < ACTIVO_CONCURRENCY_MAX) {
    const token = { signal: signal || null };
    activoActiveSlots.add(token);
    return token;
  }
  return new Promise((resolve, reject) => {
    let settled = false;
    const cleanup = () => {
      if (signal && onAbort) signal.removeEventListener("abort", onAbort);
    };
    const entry = {
      grant: () => {
        if (settled) return false;
        settled = true;
        cleanup();
        if (signal?.aborted) {
          reject(createAbortError());
          return false;
        }
        const token = { signal: signal || null };
        activoActiveSlots.add(token);
        resolve(token);
        return true;
      },
    };
    const onAbort = () => {
      if (settled) return;
      settled = true;
      cleanup();
      const idx = activoWaitQueue.indexOf(entry);
      if (idx >= 0) activoWaitQueue.splice(idx, 1);
      reject(createAbortError());
    };
    if (signal) signal.addEventListener("abort", onAbort, { once: true });
    activoWaitQueue.push(entry);
  });
}

function releaseActivoFetchSlot(token = null) {
  if (token) {
    activoActiveSlots.delete(token);
  } else {
    const first = activoActiveSlots.values().next().value;
    if (first) activoActiveSlots.delete(first);
  }
  drainActivoWaitQueue();
}

async function runWithActivoConcurrencyLimit(taskFn, { signal } = {}) {
  const pendingSlot = acquireActivoFetchSlot({ signal });
  const token = pendingSlot && typeof pendingSlot.then === "function"
    ? await pendingSlot
    : pendingSlot;
  try {
    return await taskFn();
  } finally {
    releaseActivoFetchSlot(token);
  }
}

function cancelActiveAssetRequests() {
  if (activeAssetAbortController) {
    try {
      activeAssetAbortController.abort();
    } catch {}
  }
  activeAssetAbortController = typeof AbortController === "function" ? new AbortController() : null;
  activoBoardRequestSequence += 1;
  marketChartRequestSequence += 1;
  fundamentalTrendRequestSequence += 1;
  fundamentalResearchRequestSequence += 1;
  valuationRequestSequence += 1;
  listedCompanyReportRequest += 1;
  if (typeof cryptoDerivativesRequest === "number") cryptoDerivativesRequest += 1;
  activeAssetSubtabKeys.clear();
  if (typeof setChartBusy === "function") setChartBusy(false);
  if (typeof setFundamentalBusy === "function") setFundamentalBusy(false, { forceReset: true });
  for (const retryId of [
    "chart-retry-button",
    "fundamental-trend-retry-button",
    "fundamental-research-retry-button",
  ]) {
    const rb = byId(retryId);
    if (rb) rb.classList.add("hidden");
  }
  const reportArea = byId("report-area");
  if (reportArea) reportArea.setAttribute("aria-busy", "false");
  const button = byId("report-button");
  if (button && typeof setButtonBusy === "function") {
    setButtonBusy(button, false, "Consultando…", "Consultar análisis");
  }
  const valuationCard = byId("valuation-card");
  if (valuationCard) valuationCard.setAttribute("aria-busy", "false");
  const valuationBtn = byId("query-valuation");
  if (valuationBtn && typeof setButtonBusy === "function") {
    setButtonBusy(valuationBtn, false, "Consultando…", "Cargar valoración");
  }
  const subtab = typeof activeAssetSubtabId === "string" ? activeAssetSubtabId : "mercado";
  setActiveAssetContextState({
    status: "cancelled",
    assetId: selectedMarketAsset || null,
    knownAt: byId("report-known-at")?.value?.trim() || "",
    subtab,
    requestKey: null,
    reason: "user_cancelled",
    message: "Consulta cancelada.",
  });
}
let chartSettings = { ...DEFAULT_CHART_SETTINGS, ...DEFAULT_SMA_COLORS };
const chartSeriesVisibility = {
  "sma-5": true,
  "sma-20": true,
  "sma-50": true,
  bollinger: true,
  volume: true,
};

function marketAssetPresentation() {
  const presentation = marketAssets[selectedMarketAsset];
  if (!presentation) throw new Error("El activo seleccionado no pertenece al catálogo disponible.");
  return presentation;
}

function assetDisplayLabel(assetId) {
  const presentation = marketAssets[String(assetId ?? "").trim()];
  if (!presentation) return "Activo no disponible";
  return `${presentation.symbol} · ${presentation.name}`;
}

function marketAssetFromDescriptor(descriptor) {
  const assetClassLabels = {
    equity: "Análisis de acciones",
    etf: "Análisis de ETF",
    crypto: "Análisis de criptoactivos",
  };
  const providerLabel = descriptor.provider === "alpaca"
    ? "Alpaca Market Data · IEX parcial"
    : descriptor.provider === "coinbase"
      ? "Coinbase Exchange · mercado 24/7"
      : descriptor.provider;
  const volumeLabel = descriptor.asset_class === "etf"
    ? "participaciones"
    : descriptor.asset_class === "crypto"
      ? descriptor.volume_unit
      : "acciones";
  const normalizedExchange = String(descriptor.exchange || "UNKNOWN").trim() || "UNKNOWN";
  return Object.freeze({
    assetId: descriptor.asset_id,
    symbol: descriptor.symbol,
    name: descriptor.name,
    exchange: normalizedExchange,
    quoteCurrency: descriptor.quote_currency,
    breadcrumb: `${assetClassLabels[descriptor.asset_class] || "Análisis de mercado"} / ${normalizedExchange}`,
    meta: `${normalizedExchange} · ${descriptor.quote_currency}${descriptor.source_id.includes("iex") ? " · IEX parcial" : descriptor.source_id.includes("coinbase") ? " · mercado 24/7" : ""}`,
    sourceId: descriptor.source_id,
    schemaVersion: descriptor.chart_schema_version,
    intradaySourceId: descriptor.intraday_source_id,
    intradaySchemaVersion: descriptor.intraday_schema_version,
    volumeUnit: descriptor.volume_unit,
    volumeLabel,
    assetClass: descriptor.asset_class,
    defaultMarketStart: descriptor.default_market_start,
    analysisFamily: descriptor.analysis.family,
    marketMode: descriptor.analysis.market_mode,
    fundamentalMode: descriptor.analysis.fundamental_mode,
    hasFundamentals: descriptor.has_fundamentals,
    hasCorporateValuation: descriptor.has_corporate_valuation,
    supportsCryptoDerivatives: descriptor.supports_crypto_derivatives === true,
    fundamentalFrequencies: descriptor.fundamental_frequencies,
    refreshLabel: `Actualizar ${descriptor.symbol}`,
    refreshSource: descriptor.has_fundamentals
      ? `${providerLabel} · ${descriptor.provider_identifier} + SEC EDGAR`
      : `${providerLabel} · ${descriptor.provider_identifier}`,
  });
}

function resolveMarketAssetSelection(assets, selectedAssetId) {
  if (selectedAssetId && assets.some((asset) => asset.asset_id === selectedAssetId)) {
    return selectedAssetId;
  }
  return assets[0].asset_id;
}

async function loadMarketAssets() {
  const payload = await api("/api/market-assets");
  if (
    payload.schema_version !== "market-asset-universe-v5"
    || !Array.isArray(payload.assets)
    || payload.assets.length === 0
  ) {
    throw new Error("El catálogo de mercado no tiene un contrato compatible.");
  }
  marketAssets = Object.freeze(
    Object.fromEntries(
      payload.assets.map((descriptor) => [
        descriptor.asset_id,
        marketAssetFromDescriptor(descriptor),
      ]),
    ),
  );
  selectedMarketAsset = resolveMarketAssetSelection(payload.assets, selectedMarketAsset);
  marketStartByAsset.clear();
  for (const [assetId, presentation] of Object.entries(marketAssets)) {
    marketStartByAsset.set(assetId, presentation.defaultMarketStart);
  }
  const input = byId("market-asset-search");
  const listbox = byId("market-asset-listbox");
  const groups = {
    equity: { label: "Acciones", options: [] },
    etf: { label: "ETF", options: [] },
    crypto: { label: "Cripto", options: [] },
  };
  payload.assets.forEach((descriptor) => {
    const cls = descriptor.asset_class;
    if (groups[cls]) {
      groups[cls].options.push(descriptor);
    }
  });

  window.comboboxData = [];
  for (const group of Object.values(groups)) {
    if (group.options.length > 0) {
      window.comboboxData.push({ type: "group", label: group.label });
      group.options.forEach(opt => {
        window.comboboxData.push({ type: "option", data: opt });
      });
    }
  }

  input.value = marketAssets[selectedMarketAsset].symbol + " — " + marketAssets[selectedMarketAsset].name;

  function renderListbox(filter = "") {
    listbox.replaceChildren();
    const lowerFilter = filter.toLowerCase();
    let hasOptions = false;
    let currentGroupLi = null;
    let groupHasOptions = false;

    window.comboboxData.forEach((item, index) => {
      if (item.type === "group") {
        if (currentGroupLi && !groupHasOptions) {
           currentGroupLi.remove();
        }
        currentGroupLi = document.createElement("li");
        currentGroupLi.className = "combobox-group";
        currentGroupLi.role = "presentation";
        currentGroupLi.textContent = item.label;
        listbox.appendChild(currentGroupLi);
        groupHasOptions = false;
      } else {
        const text = `${item.data.symbol} — ${item.data.name}`;
        if (!filter || text.toLowerCase().includes(lowerFilter)) {
          const li = document.createElement("li");
          li.className = "combobox-option";
          li.role = "option";
          li.id = `combobox-option-${item.data.asset_id.replace(/:/g, "-")}`;
          li.dataset.value = item.data.asset_id;
          li.textContent = text;
          if (item.data.asset_id === selectedMarketAsset && !filter) {
            li.setAttribute("aria-selected", "true");
          }
          li.addEventListener("click", () => {
            selectComboboxOption(item.data.asset_id);
          });
          listbox.appendChild(li);
          groupHasOptions = true;
          hasOptions = true;
        }
      }
    });
    if (currentGroupLi && !groupHasOptions) {
       currentGroupLi.remove();
    }
    if (!hasOptions) {
      const li = document.createElement("li");
      li.className = "combobox-empty";
      li.role = "presentation";
      li.textContent = "No se encontraron activos.";
      listbox.appendChild(li);
    }
  }

  function openListbox() {
    input.setAttribute("aria-expanded", "true");
    listbox.hidden = false;
    renderListbox(input.value !== (marketAssets[selectedMarketAsset].symbol + " — " + marketAssets[selectedMarketAsset].name) ? input.value : "");
  }

  function closeListbox() {
    input.setAttribute("aria-expanded", "false");
    listbox.hidden = true;
    input.removeAttribute("aria-activedescendant");
    const active = listbox.querySelector(".combobox-option.active");
    if (active) active.classList.remove("active");
  }

  async function selectComboboxOption(assetId) {
    const { activate = true } = arguments[1] || {};
    const presentation = marketAssets[assetId];
    if (!presentation) {
      closeListbox();
      return false;
    }
    if (assetId === selectedMarketAsset) {
      closeListbox();
      input.value = presentation.symbol + " — " + presentation.name;
      return true;
    }
    input.value = presentation.symbol + " — " + presentation.name;
    closeListbox();
    marketStartByAsset.set(selectedMarketAsset, byId("market-start").value);
    selectedMarketAsset = assetId;
    if (typeof invalidateScreeningOutcomes === "function") invalidateScreeningOutcomes();
    const currentKnownAt = byId("report-known-at").value.trim() || defaultKnownAtCut();
    byId("report-known-at").value = currentKnownAt;
    renderKnownAtCut(currentKnownAt);
    clearActiveAssetContextSync(presentation);
    // An asset switch starts at the market surface, as the former sidebar
    // navigation did; capability changes still use the same deterministic
    // fallback in selectAssetSubtab().
    activeAssetSubtabId = "mercado";
    applySelectedMarketAsset();
    applyChartSettings();
    if (typeof resetMlResearchReport === "function") resetMlResearchReport();
    if (typeof resetExperimentsExplorer === "function") resetExperimentsExplorer();
    if (typeof resetReadinessPanel === "function") resetReadinessPanel();

    // The former asset-specific fan-out (`presentation.hasFundamentals`,
    // `queryReport()`, and its companion queries) is intentionally centralized
    // in the visible-board dispatcher below.
    invalidateNavigationDependencies("asset_select", { assetId });
    if (activate) {
      activateBoard(boardIdFromLocationHash(), { focus: false });
    }
    return true;
  }

  selectMarketAssetForNavigation = (assetId) =>
    selectComboboxOption(assetId, { activate: false });

  input.addEventListener("focus", openListbox);
  input.addEventListener("input", () => {
    openListbox();
  });

  input.addEventListener("keydown", (e) => {
    if (listbox.hidden && e.key !== "Escape" && e.key !== "Tab") {
      openListbox();
    }
    const options = Array.from(listbox.querySelectorAll(".combobox-option"));
    if (!options.length) return;

    let activeIndex = options.findIndex(opt => opt.classList.contains("active"));

    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (activeIndex < options.length - 1) activeIndex++;
      else activeIndex = 0;
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (activeIndex > 0) activeIndex--;
      else activeIndex = options.length - 1;
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (activeIndex >= 0) {
        selectComboboxOption(options[activeIndex].dataset.value);
      } else if (options.length === 1) {
        selectComboboxOption(options[0].dataset.value);
      }
      return;
    } else if (e.key === "Escape") {
      e.preventDefault();
      closeListbox();
      input.value = marketAssets[selectedMarketAsset].symbol + " — " + marketAssets[selectedMarketAsset].name;
      return;
    } else {
      return;
    }

    options.forEach(opt => opt.classList.remove("active"));
    if (activeIndex >= 0) {
      options[activeIndex].classList.add("active");
      input.setAttribute("aria-activedescendant", options[activeIndex].id);
      options[activeIndex].scrollIntoView({ block: "nearest" });
    }
  });

  document.addEventListener("click", (e) => {
    if (!byId("asset-combobox-container").contains(e.target)) {
      if (!listbox.hidden) {
        closeListbox();
        input.value = marketAssets[selectedMarketAsset].symbol + " — " + marketAssets[selectedMarketAsset].name;
      }
    }
  });
}

function preferenceToggle(asset, kind, label) {
  const wrapper = createElement("label", "preference-toggle");
  const input = document.createElement("input");
  input.type = "checkbox";
  input.dataset.assetId = asset.asset_id;
  input.dataset.preferenceKind = kind;
  input.checked = Boolean(asset[kind]);
  input.disabled = !asset.available || (kind !== "watchlist" && !asset.watchlist);
  const accessible = createElement(
    "span",
    "visually-hidden",
    `${label}: ${asset.symbol}`,
  );
  wrapper.append(input, accessible);
  return wrapper;
}

function prioritizeAssetSelector(payload) {
  const ordered = payload.assets.filter((asset) => asset.available && marketAssets[asset.asset_id]);
  const groups = {
    equity: { label: "Acciones", options: [] },
    etf: { label: "ETF", options: [] },
    crypto: { label: "Cripto", options: [] },
  };
  ordered.forEach((asset) => {
    const cls = marketAssets[asset.asset_id]?.assetClass || "equity";
    if (groups[cls]) {
      groups[cls].options.push({
        asset_id: asset.asset_id,
        symbol: asset.favorite ? `★ ${asset.symbol}` : asset.symbol,
        name: asset.name
      });
    }
  });

  window.comboboxData = [];
  for (const group of Object.values(groups)) {
    if (group.options.length > 0) {
      window.comboboxData.push({ type: "group", label: group.label });
      group.options.forEach(opt => {
        window.comboboxData.push({ type: "option", data: opt });
      });
    }
  }
}

function renderAssetPreferencesWindow() {
  const rows = [...document.querySelectorAll("#asset-preferences-list .preference-row")];
  const visibleCount = progressiveCollectionVisibleCount(
    rows.length,
    assetPreferencesVisibleCount,
  );
  assetPreferencesVisibleCount = visibleCount;
  rows.forEach((row, index) => {
    row.hidden = index >= visibleCount;
  });
  renderProgressiveCollectionControls(
    byId("asset-preferences-collection-status"),
    byId("asset-preferences-collection-controls"),
    rows.length,
    visibleCount,
    {
      label: "activos",
      onMore: () => {
        assetPreferencesVisibleCount += PROGRESSIVE_COLLECTION_PAGE_SIZE;
        renderAssetPreferencesWindow();
      },
      onLess: () => {
        assetPreferencesVisibleCount = PROGRESSIVE_COLLECTION_PAGE_SIZE;
        renderAssetPreferencesWindow();
      },
    },
  );
}

function renderAssetPreferences(payload) {
  if (
    payload.schema_version !== "asset-preferences-view-v1"
    || !Array.isArray(payload.assets)
  ) {
    throw new Error("Las preferencias locales no tienen un contrato compatible.");
  }
  assetPreferencesSnapshot = payload;
  assetPreferencesVisibleCount = PROGRESSIVE_COLLECTION_PAGE_SIZE;
  const list = byId("asset-preferences-list");
  list.replaceChildren();
  for (const asset of payload.assets) {
    const row = createElement(
      "div",
      `preference-row${asset.available ? "" : " unavailable"}`,
    );
    row.dataset.assetId = asset.asset_id;
    const identity = createElement("div", "preference-asset");
    identity.append(
      createElement("strong", "", `${asset.favorite ? "★ " : ""}${asset.symbol} — ${asset.name}`),
      createElement(
        "small",
        "",
        asset.available
          ? `${asset.provider} · ${asset.frequencies.join(", ")} · ${asset.source_ids.length} fuentes`
          : "No disponible en el catálogo actual · fuera de ejecución",
      ),
    );
    const watchlist = preferenceToggle(asset, "watchlist", "Watchlist");
    const favorite = preferenceToggle(asset, "favorite", "Favorito");
    const autoStatus = createElement(
      "span",
      "preference-toggle",
      asset.effective_scheduled_refresh ? "Activo" : "Inactivo",
    );
    autoStatus.setAttribute(
      "aria-label",
      `Actualización automática: ${asset.effective_scheduled_refresh ? "activa" : "inactiva"}`,
    );
    row.append(identity, watchlist, favorite, autoStatus);
    const watchlistInput = watchlist.querySelector("input");
    watchlistInput.addEventListener("change", () => {
      const enabled = watchlistInput.checked && asset.available;
      const favoriteInput = favorite.querySelector("input");
      favoriteInput.disabled = !enabled;
      if (!enabled) favoriteInput.checked = false;
    });
    list.append(row);
  }
  byId("asset-preferences-summary").textContent =
    `${formatInteger(payload.watchlist_count)} en watchlist · `
    + `${formatInteger(payload.favorite_count)} favoritos · `
    + `${formatInteger(payload.scheduled_asset_count)} en automático`
    + (payload.scheduler_enabled
      ? ` · ${formatInteger(payload.scheduled_job_count)} trabajos activos`
      : "");
  const revisionStatus = payload.source === "persisted"
    ? `Revisión ${payload.revision_id.slice(0, 8)} · ${formatInstant(payload.created_at)}`
    : "Valores efectivos de la configuración CLI; aún no se escribió una revisión.";
  const scopeNotice = payload.scheduler_enabled
    ? ` · Actualización automática activa para los ${formatInteger(payload.scheduled_asset_count)} activos compatibles del catálogo (con frecuencias soportadas por cada fuente); watchlist y favoritos no alteran la cola.`
    : " Scheduler desactivado; 0 trabajos efectivos.";
  byId("asset-preferences-status").textContent = `${revisionStatus}${scopeNotice}`;
  renderAssetPreferencesWindow();
  prioritizeAssetSelector(payload);
}

async function loadAssetPreferences() {
  renderAssetPreferences(await api("/api/v1/asset-preferences"));
}

function preferenceEntriesFromForm() {
  const priorScheduledByAsset = new Map(
    (Array.isArray(assetPreferencesSnapshot?.assets) ? assetPreferencesSnapshot.assets : [])
      .filter((item) => item && item.asset_id)
      .map((item) => [item.asset_id, Boolean(item.scheduled_refresh)]),
  );
  return [...document.querySelectorAll("#asset-preferences-list .preference-row")]
    .map((row) => {
      const input = (kind) => Boolean(
        row.querySelector(`[data-preference-kind="${kind}"]`)?.checked,
      );
      const watchlist = input("watchlist");
      return {
        asset_id: row.dataset.assetId,
        watchlist,
        favorite: watchlist && input("favorite"),
        scheduled_refresh: watchlist && Boolean(priorScheduledByAsset.get(row.dataset.assetId)),
      };
    })
    .sort((left, right) => left.asset_id.localeCompare(right.asset_id));
}

async function saveAssetPreferences() {
  if (assetPreferencesSnapshot === null) return;
  const button = byId("save-asset-preferences");
  setButtonBusy(button, true, "Guardando…", "Guardar preferencias");
  try {
    const payload = await api("/api/v1/asset-preferences", {
      method: "PUT",
      body: JSON.stringify({
        schema_version: "asset-preferences-update-v1",
        expected_revision_id: assetPreferencesSnapshot.revision_id,
        expected_fingerprint: assetPreferencesSnapshot.fingerprint,
        entries: preferenceEntriesFromForm(),
      }),
    });
    renderAssetPreferences(payload);
    if (typeof invalidateNavigationDependencies === "function") {
      invalidateNavigationDependencies("preferences_change", { source: "save_asset_preferences" });
    }
    byId("asset-preferences-status").textContent = payload.scheduler_enabled
      ? `Preferencias guardadas · ${formatInteger(payload.scheduled_job_count)} trabajos activos`
      : "Preferencias guardadas · scheduler desactivado; 0 trabajos efectivos";
    await refreshOverview({ manual: false });
  } catch (error) {
    if (error.code === "asset_preferences_conflict") {
      await loadAssetPreferences();
    } else if (typeof invalidateNavigationDependencies === "function") {
      invalidateNavigationDependencies("operation_uncertain", { operation: "asset_preferences" });
    }
    byId("asset-preferences-status").textContent = error.message;
  } finally {
    setButtonBusy(button, false, "Guardando…", "Guardar preferencias");
  }
}

function isIntradayInterval(value = chartSettings.interval) {
  const presentation = marketAssets[selectedMarketAsset];
  return Boolean(presentation?.intradaySourceId)
    && BTC_INTRADAY_INTERVAL_VALUES.has(value);
}

function marketChartPeriod() {
  if (isIntradayInterval()) return "24h";
  return MARKET_CHART_PERIOD_BY_INTERVAL[chartSettings.interval] || "1y";
}

function marketChartPeriodLabel(period) {
  return MARKET_CHART_PERIOD_LABELS[period] || "Rango consultado";
}

const ASSET_SCOPE_BOARD_IDS = new Set(["activo"]);
let activeAssetSubtabId = "mercado";

function assetSubtabButtons() {
  return [...document.querySelectorAll(".asset-subtab")];
}

function assetSubtabIsAvailable(button) {
  return Boolean(button) && !button.classList.contains("hidden") && !button.disabled;
}

let suppressAssetSubtabDispatch = false;

function selectAssetSubtab(requestedId) {
  const buttons = assetSubtabButtons();
  const marketButton = buttons.find((button) => button.dataset.assetSubtab === "mercado");
  const requestedButton = buttons.find((button) => button.dataset.assetSubtab === requestedId);
  const selectedButton = assetSubtabIsAvailable(requestedButton)
    ? requestedButton
    : marketButton;
  if (!selectedButton) return;

  activeAssetSubtabId = selectedButton.dataset.assetSubtab;
  for (const button of buttons) {
    const selected = button === selectedButton;
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
    const section = byId(button.getAttribute("aria-controls"));
    if (section) section.hidden = !selected;
  }
  if (
    !suppressAssetSubtabDispatch
    && boardDataReady
    && typeof loadActivoCurrentSubtab === "function"
    && typeof boardIdFromLocationHash === "function"
    && boardIdFromLocationHash() === "activo"
  ) {
    void loadActivoCurrentSubtab();
  }
}

function renderAssetScopeForBoard(boardId, options = {}) {
  const scopeBar = byId("asset-scope-bar");
  const shouldShow = ASSET_SCOPE_BOARD_IDS.has(boardId);
  scopeBar.hidden = !shouldShow;
  if (!shouldShow) return;

  const activeBoard = byId(`board-${boardId}`);
  if (activeBoard) activeBoard.prepend(scopeBar);
  const subtabs = byId("asset-subtabs");
  subtabs.hidden = boardId !== "activo";
  if (boardId === "activo") {
    const previousSuppress = suppressAssetSubtabDispatch;
    suppressAssetSubtabDispatch = options.dispatchSubtabLoad === false;
    try {
      selectAssetSubtab(activeAssetSubtabId);
    } finally {
      suppressAssetSubtabDispatch = previousSuppress;
    }
  }
}

function initializeAssetSubtabs() {
  const buttons = assetSubtabButtons();
  for (const button of buttons) {
    button.addEventListener("click", () => {
      selectAssetSubtab(button.dataset.assetSubtab);
    });
    button.addEventListener("keydown", (event) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const available = buttons.filter(assetSubtabIsAvailable);
      const currentIndex = available.indexOf(button);
      const nextIndex = event.key === "Home"
        ? 0
        : event.key === "End"
          ? available.length - 1
          : (currentIndex + (event.key === "ArrowRight" ? 1 : -1) + available.length) % available.length;
      const next = available[nextIndex];
      selectAssetSubtab(next.dataset.assetSubtab);
      next.focus();
    });
  }
}

function defaultKnownAtCut() {
  const cut = new Date();
  cut.setUTCHours(0, 0, 0, 0);
  return cut.toISOString();
}

function applySelectedMarketAsset() {
  const presentation = marketAssetPresentation();
  if (BTC_INTRADAY_INTERVAL_VALUES.has(chartSettings.interval)) {
    chartSettings = { ...chartSettings, interval: DEFAULT_CHART_SETTINGS.interval };
  }
  const intervalSelect = byId("chart-interval");
  const intervals = DAILY_MARKET_INTERVALS;
  intervalSelect.replaceChildren(
    ...intervals.map((interval) => {
      const option = document.createElement("option");
      option.value = interval.value;
      option.textContent = interval.label;
      return option;
    }),
  );
  intervalSelect.value = chartSettings.interval;
  byId("asset-symbol").textContent = presentation.symbol;
  byId("asset-name").textContent = presentation.name;
  byId("asset-name").title = presentation.name;
  byId("asset-avatar-text").textContent = presentation.symbol.charAt(0);
  byId("asset-meta").textContent = presentation.meta;
  byId("asset-price").textContent = "—";
  byId("asset-daily-change").textContent = "—";
  byId("asset-daily-change").className = "asset-change neutral";
  byId("market-chart-symbol").textContent = presentation.symbol;
  byId("market-chart").setAttribute(
    "aria-label",
    `Gráfico histórico interactivo de ${presentation.symbol}. Usa la rueda del mouse para cambiar el zoom, arrastra horizontalmente para desplazar la vista y usa las flechas para recorrer fechas.`,
  );
  byId("fundamental-chart-symbol").textContent = presentation.symbol;
  byId("chart-point-volume-label").textContent = `Volumen (${presentation.volumeLabel})`;
  byId("snapshot-volume-label").textContent = `Volumen (${presentation.volumeLabel})`;
  byId("chart-table-volume-label").textContent = `Volumen (${presentation.volumeLabel})`;
  document.title = `${presentation.name} (${presentation.symbol}) · Investment Analyst`;
  for (const element of document.querySelectorAll("[data-fundamental-only]")) {
    element.classList.toggle("hidden", !presentation.hasFundamentals);
  }
  for (const element of document.querySelectorAll("[data-valuation-only]")) {
    element.classList.toggle("hidden", !presentation.hasFundamentals);
  }
  for (const element of document.querySelectorAll("[data-complete-run-only]")) {
    element.classList.toggle("hidden", !presentation.hasFundamentals);
  }
  for (const element of document.querySelectorAll("[data-fundamental-run-only]")) {
    element.classList.toggle("hidden", !presentation.hasFundamentals);
  }
  for (const element of document.querySelectorAll("[data-complete-analysis-only]")) {
    element.classList.toggle("hidden", !presentation.hasFundamentals);
  }
  for (const element of document.querySelectorAll("[data-crypto-derivatives-only]")) {
    element.classList.toggle("hidden", !presentation.supportsCryptoDerivatives);
  }
  selectAssetSubtab(activeAssetSubtabId);
  const supportedFrequencies = new Set(presentation.fundamentalFrequencies);
  if (
    presentation.hasFundamentals
    && !supportedFrequencies.has(selectedFundamentalFrequency)
  ) {
    selectFundamentalFrequency(presentation.fundamentalFrequencies[0]);
  }
  for (const button of document.querySelectorAll(".frequency-button")) {
    button.classList.toggle(
      "hidden",
      presentation.hasFundamentals
        && !supportedFrequencies.has(button.dataset.frequency),
    );
  }
  for (const selectId of ["report-frequency", "run-frequency"]) {
    for (const option of byId(selectId).options) {
      option.disabled = presentation.hasFundamentals
        && !supportedFrequencies.has(option.value);
    }
    if (
      presentation.hasFundamentals
      && !supportedFrequencies.has(byId(selectId).value)
    ) {
      byId(selectId).value = presentation.fundamentalFrequencies[0];
    }
  }
  byId("asset-refresh-title").textContent = presentation.refreshLabel;
  byId("run-source-label").textContent = presentation.refreshSource;
  byId("run-note").textContent = presentation.hasFundamentals
    ? "Mercado y SEC se actualizan de forma serial e independiente; un fallo SEC no revierte el mercado persistido."
    : isIntradayInterval()
      ? "Actualiza primero el histórico diario y después las últimas 24 horas intradía."
      : `Solo actualiza mercado ${presentation.symbol}; no simula fundamentales ni ejecuta operaciones.`;
  byId("run-button").textContent = presentation.hasFundamentals
    ? "Ejecutar actualización"
    : presentation.refreshLabel;
  byId("market-start").value = marketStartByAsset.get(selectedMarketAsset);
}

function resetCryptoDerivatives() {
  cryptoDerivativesPayload = null;
  cryptoDerivativesRequest += 1;
  byId("crypto-derivatives-panel").open = false;
  byId("crypto-derivatives-content").setAttribute("aria-busy", "false");
  byId("crypto-derivatives-coverage").textContent = "Sin consultar";
  byId("crypto-derivatives-status").textContent = "Abre este panel para consultar evidencia local.";
  byId("crypto-derivatives-context").textContent = "La consulta se carga bajo demanda con el mismo corte visible.";
  for (const identifier of [
    "derivatives-funding-168h",
    "derivatives-funding-direction",
    "derivatives-dvol-7d",
    "derivatives-dvol-direction",
    "derivatives-open-interest",
    "derivatives-current-funding",
    "derivatives-spread",
    "derivatives-diagnostic-status",
    "derivatives-range",
    "derivatives-known-at",
    "derivatives-source-ids",
    "derivatives-traceability",
    "derivatives-missing",
    "derivatives-limitations",
  ]) byId(identifier).textContent = "—";
  byId("derivatives-evidence").textContent = "Sin evidencia cargada.";
}

function cryptoDerivativesRange(knownAt) {
  const cutoff = new Date(knownAt);
  if (Number.isNaN(cutoff.valueOf())) throw new Error("El corte debe ser ISO 8601 con zona.");
  const end = cutoff.toISOString().slice(0, 10);
  cutoff.setUTCDate(cutoff.getUTCDate() - 89);
  return { start: cutoff.toISOString().slice(0, 10), end };
}

function formatDerivativeValue(value, unit = "") {
  if (!value || typeof value.value !== "string") return "No disponible";
  const parsed = parseDecimalValueForDisplay(value.value);
  if (!parsed) return value.value;
  const suffix = unit || value.unit || "";
  if (suffix === "bps") return `${formatDecimalRatio(value.value, 2)} bps`;
  if (suffix === "percent" || suffix === "%") {
    return formatDecimalPercentFromRatio(value.value, { decimals: 4, signed: false });
  }
  const roundedText = formatDecimalRatio(value.value, 6, { trimTrailingZeros: true, minDecimals: 2 });
  return `${roundedText}${suffix ? ` ${suffix}` : ""}`;
}

function derivativeDirection(value) {
  const labels = {
    positive: "Positiva",
    negative: "Negativa",
    zero: "Sin variación",
    rising: "En aumento",
    falling: "En descenso",
    unchanged: "Sin variación",
    unavailable: "No disponible",
  };
  return labels[value] || "No disponible";
}

function renderCryptoDerivatives(payload) {
  if (
    payload?.schema_version !== "crypto-derivatives-query-result-v1"
    || payload.asset_id !== selectedMarketAsset
    || !payload.diagnostic
    || !payload.coverage
  ) throw new Error("La evidencia de derivados no coincide con el activo o el contrato solicitado.");
  const diagnostic = payload.diagnostic;
  const coverage = payload.coverage;
  byId("derivatives-funding-168h").textContent = formatDerivativeValue(diagnostic.funding_sum_168h);
  byId("derivatives-funding-direction").textContent = derivativeDirection(diagnostic.funding_direction);
  byId("derivatives-dvol-7d").textContent = formatDerivativeValue(diagnostic.dvol_change_7d);
  byId("derivatives-dvol-direction").textContent = derivativeDirection(diagnostic.dvol_direction);
  byId("derivatives-open-interest").textContent = formatDerivativeValue(diagnostic.latest_open_interest);
  const currentFunding = formatDerivativeValue(diagnostic.latest_current_funding);
  const funding8h = formatDerivativeValue(diagnostic.latest_funding_8h);
  byId("derivatives-current-funding").textContent = `${currentFunding} / ${funding8h}`;
  byId("derivatives-spread").textContent = formatDerivativeValue(diagnostic.latest_spread_bps, "bps");
  byId("derivatives-diagnostic-status").textContent = translated(
    diagnostic.status,
    STATUS_LABELS,
    diagnostic.status,
  );
  byId("crypto-derivatives-coverage").textContent = translated(
    diagnostic.status,
    STATUS_LABELS,
    diagnostic.status,
  );
  byId("derivatives-range").textContent = `${coverage.requested_start} – ${coverage.requested_end}`;
  byId("derivatives-known-at").textContent = formatInstant(payload.known_at);
  byId("derivatives-source-ids").textContent = payload.source_ids.join(" · ");
  byId("derivatives-traceability").textContent = payload.traceability_verified ? "Verificada" : "No verificada";
  byId("derivatives-missing").textContent = diagnostic.missing_requirements.length
    ? diagnostic.missing_requirements.join(" · ")
    : "Ninguno";
  byId("derivatives-limitations").textContent = diagnostic.limitations.length
    ? diagnostic.limitations.join(" · ")
    : "No se declararon limitaciones adicionales.";
  byId("derivatives-evidence").textContent = JSON.stringify(
    {
      diagnostic_id: diagnostic.diagnostic_id,
      observation_ids: diagnostic.observation_ids,
      metric_result_ids: diagnostic.metric_result_ids,
      raw_record_ids: payload.raw_record_ids,
    },
    null,
    2,
  );
  byId("crypto-derivatives-context").textContent = `${marketAssetPresentation().symbol} · Deribit · corte ${formatInstant(payload.known_at)}`;
  byId("crypto-derivatives-status").textContent = `${formatInteger(coverage.funding_observation_count)} observaciones de financiación · ${formatInteger(coverage.dvol_observation_count)} DVOL · ${formatInteger(coverage.summary_snapshot_count)} snapshots de resumen.`;
}

async function queryCryptoDerivatives() {
  const assetId = selectedMarketAsset;
  const knownAt = byId("report-known-at").value.trim();
  const presentation = marketAssets[assetId];
  if (!presentation?.supportsCryptoDerivatives) return;
  const request = ++cryptoDerivativesRequest;
  const content = byId("crypto-derivatives-content");
  content.setAttribute("aria-busy", "true");
  byId("crypto-derivatives-status").textContent = "Consultando evidencia local de derivados…";
  try {
    const range = cryptoDerivativesRange(knownAt);
    const parameters = new URLSearchParams({ asset_id: assetId, ...range, known_at: knownAt });
    const payload = await api(`/api/v1/crypto-derivatives?${parameters.toString()}`);
    if (
      request !== cryptoDerivativesRequest
      || assetId !== selectedMarketAsset
      || knownAt !== byId("report-known-at").value.trim()
    ) return;
    cryptoDerivativesPayload = payload;
    renderCryptoDerivatives(payload);
  } catch (error) {
    if (
      request !== cryptoDerivativesRequest
      || assetId !== selectedMarketAsset
      || knownAt !== byId("report-known-at").value.trim()
    ) return;
    cryptoDerivativesPayload = null;
    byId("crypto-derivatives-coverage").textContent = "No disponible";
    byId("crypto-derivatives-status").textContent = error.message;
  } finally {
    if (
      request === cryptoDerivativesRequest
      && assetId === selectedMarketAsset
      && knownAt === byId("report-known-at").value.trim()
    ) {
      content.setAttribute("aria-busy", "false");
    }
  }
}

function applyTheme(theme) {
  const selected = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = selected;
  document.querySelector('meta[name="theme-color"]').content = designToken("--canvas");
  const button = byId("theme-toggle");
  button.title = selected === "dark" ? "Tema claro" : "Tema oscuro";
  button.setAttribute("aria-pressed", String(selected === "dark"));
  button.setAttribute(
    "aria-label",
    selected === "dark" ? "Cambiar al tema claro" : "Cambiar al tema oscuro",
  );
}

function initializeTheme() {
  let stored = null;
  try {
    stored = window.localStorage.getItem(THEME_STORAGE_KEY);
  } catch (error) {
    if (!(error instanceof DOMException)) throw error;
  }
  applyTheme(stored === "light" ? "light" : "dark");
}

function persistTheme(theme) {
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, theme);
  } catch (error) {
    if (!(error instanceof DOMException)) throw error;
  }
}

function normalizeChartSettings(candidate) {
  if (!candidate || typeof candidate !== "object") return null;
  const shortWindow = Number(candidate.shortWindow);
  const longWindow = Number(candidate.longWindow);
  const thirdWindow = Number(candidate.thirdWindow ?? DEFAULT_CHART_SETTINGS.thirdWindow);
  const bollingerWindow = Number(candidate.bollingerWindow ?? DEFAULT_CHART_SETTINGS.bollingerWindow);
  const bollingerMultiplier = String(
    candidate.bollingerMultiplier ?? DEFAULT_CHART_SETTINGS.bollingerMultiplier,
  );
  const thirdColor = candidate.thirdColor ?? DEFAULT_SMA_COLORS.thirdColor;
  const priceScale = candidate.priceScale === undefined ? "linear" : candidate.priceScale;
  const chartType =
    candidate.chartType === undefined ? DEFAULT_CHART_SETTINGS.chartType : candidate.chartType;
  const candidateInterval = candidate.interval === undefined ? "auto" : candidate.interval;
  const interval = BTC_INTRADAY_INTERVAL_VALUES.has(candidateInterval)
    ? DEFAULT_CHART_SETTINGS.interval
    : candidateInterval;
  const colorPattern = /^#[0-9a-f]{6}$/i;
  if (
    !Number.isInteger(shortWindow) ||
    !Number.isInteger(longWindow) ||
    !Number.isInteger(thirdWindow) ||
    shortWindow < 2 ||
    shortWindow > 200 ||
    longWindow < 3 ||
    longWindow > 399 ||
    thirdWindow < 4 ||
    thirdWindow > 400 ||
    !Number.isInteger(bollingerWindow) ||
    bollingerWindow < 2 ||
    bollingerWindow > 400 ||
    !/^(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$/.test(bollingerMultiplier) ||
    Number(bollingerMultiplier) <= 0 ||
    Number(bollingerMultiplier) > 100 ||
    shortWindow >= longWindow ||
    longWindow >= thirdWindow ||
    !colorPattern.test(candidate.shortColor) ||
    !colorPattern.test(candidate.longColor) ||
    !colorPattern.test(thirdColor) ||
    !["linear", "logarithmic"].includes(priceScale) ||
    !["line", "candlestick"].includes(chartType) ||
    ![
      "auto",
      "1d",
      "1w",
      "1mo",
    ].includes(interval)
  ) {
    return null;
  }
  return {
    shortWindow,
    longWindow,
    thirdWindow,
    bollingerWindow,
    bollingerMultiplier,
    shortColor: candidate.shortColor.toLowerCase(),
    longColor: candidate.longColor.toLowerCase(),
    thirdColor: thirdColor.toLowerCase(),
    priceScale,
    chartType,
    interval,
  };
}

function updateSmaLabels() {
  const labels = {
    "sma-short-legend-label": `SMA ${chartSettings.shortWindow}`,
    "sma-long-legend-label": `SMA ${chartSettings.longWindow}`,
    "sma-third-legend-label": `SMA ${chartSettings.thirdWindow}`,
    "chart-point-sma-short-label": `SMA ${chartSettings.shortWindow}`,
    "chart-point-sma-long-label": `SMA ${chartSettings.longWindow}`,
    "chart-point-sma-third-label": `SMA ${chartSettings.thirdWindow}`,
    "snapshot-sma-short-distance-label": `Dist. SMA ${chartSettings.shortWindow}`,
    "snapshot-sma-long-distance-label": `Dist. SMA ${chartSettings.longWindow}`,
    "snapshot-sma-third-distance-label": `Dist. SMA ${chartSettings.thirdWindow}`,
    "chart-latest-sma-short-label": `SMA ${chartSettings.shortWindow}`,
    "chart-latest-sma-long-label": `SMA ${chartSettings.longWindow}`,
    "chart-latest-sma-third-label": `SMA ${chartSettings.thirdWindow}`,
    "chart-table-sma-short-label": `SMA ${chartSettings.shortWindow}`,
    "chart-table-sma-long-label": `SMA ${chartSettings.longWindow}`,
    "chart-table-sma-third-label": `SMA ${chartSettings.thirdWindow}`,
  };
  for (const [id, label] of Object.entries(labels)) byId(id).textContent = label;
}

function applyChartSettings() {
  byId("sma-short-window").value = String(chartSettings.shortWindow);
  byId("sma-long-window").value = String(chartSettings.longWindow);
  byId("sma-third-window").value = String(chartSettings.thirdWindow);
  byId("bollinger-window").value = String(chartSettings.bollingerWindow);
  byId("bollinger-multiplier").value = chartSettings.bollingerMultiplier;
  byId("sma-short-color").value = chartSettings.shortColor;
  byId("sma-long-color").value = chartSettings.longColor;
  byId("sma-third-color").value = chartSettings.thirdColor;
  byId("chart-price-scale").value = chartSettings.priceScale;
  byId("chart-interval").value = chartSettings.interval;
  const intraday = isIntradayInterval();
  byId("chart-settings-summary").textContent = intraday
    ? chartSettings.priceScale === "logarithmic"
      ? "Escala · Logarítmica"
      : "Escala · Lineal"
    : chartSettings.priceScale === "logarithmic"
      ? "Indicadores · Logarítmica"
      : "Indicadores · Lineal";
  document.documentElement.style.setProperty("--series-sma-5", chartSettings.shortColor);
  document.documentElement.style.setProperty("--series-sma-20", chartSettings.longColor);
  document.documentElement.style.setProperty("--series-sma-50", chartSettings.thirdColor);
  for (const button of document.querySelectorAll(".chart-type-button")) {
    const active = button.dataset.chartType === chartSettings.chartType;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  }
  for (const element of document.querySelectorAll("[data-sma-only]")) {
    element.classList.toggle("hidden", intraday);
  }
  const candlesticks = chartSettings.chartType === "candlestick";
  byId("price-series-legend-label").textContent = candlesticks ? "Velas" : "Cierre";
  byId("price-series-swatch").className =
    `legend-swatch ${candlesticks ? "candles" : "close"}`;
  updateSmaLabels();
}

function initializeChartSettings() {
  // Always start from the current-theme defaults: captureDefaultSmaColors()
  // has already run in initialize(), right after initializeTheme(), so this
  // base is correct even when nothing is stored below.
  chartSettings = { ...DEFAULT_CHART_SETTINGS, ...DEFAULT_SMA_COLORS };
  let stored = null;
  try {
    stored = window.localStorage.getItem(CHART_SETTINGS_STORAGE_KEY);
  } catch (error) {
    if (!(error instanceof DOMException)) throw error;
  }
  if (stored !== null) {
    try {
      chartSettings = normalizeChartSettings(JSON.parse(stored)) || {
        ...DEFAULT_CHART_SETTINGS,
        ...DEFAULT_SMA_COLORS,
      };
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      chartSettings = { ...DEFAULT_CHART_SETTINGS, ...DEFAULT_SMA_COLORS };
    }
  }
  if (BTC_INTRADAY_INTERVAL_VALUES.has(chartSettings.interval)) {
    chartSettings = { ...chartSettings, interval: DEFAULT_CHART_SETTINGS.interval };
  }
  applyChartSettings();
}

function persistChartSettings() {
  try {
    const storedSettings = BTC_INTRADAY_INTERVAL_VALUES.has(chartSettings.interval)
      ? { ...chartSettings, interval: DEFAULT_CHART_SETTINGS.interval }
      : chartSettings;
    window.localStorage.setItem(CHART_SETTINGS_STORAGE_KEY, JSON.stringify(storedSettings));
  } catch (error) {
    if (!(error instanceof DOMException)) throw error;
  }
}

function createElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

// One of the five reusable absence-grammar marks: missing, not-evaluable,
// not-applicable, overdue or blocked. Each combines a shape (border style
// and icon glyph, see .absence-mark rules in tokens.css/styles.css) with a
// declared label and, for a blocked source, its declared reason — never a
// bare dash, an empty cell or a zero.
// The known_at cut is a permanent, visually distinct global control: it is
// updated here for both the collapsed traceability detail and the
// always-visible topbar chip, so every view shares the same declared cut.
function renderKnownAtCut(effectiveKnownAt) {
  const knownAt = String(effectiveKnownAt ?? "").trim();
  const cutChanged = renderedKnownAtCut !== null && renderedKnownAtCut !== knownAt;
  renderedKnownAtCut = knownAt;
  if (cutChanged && typeof invalidateScreeningOutcomes === "function") {
    invalidateScreeningOutcomes();
  }
  const formatted = knownAt && !Number.isNaN(Date.parse(knownAt)) ? knownAt : null;
  const detail = byId("known-at-status");
  const header = byId("known-at-cut-value");
  detail.replaceChildren();
  header.replaceChildren();
  if (formatted) {
    detail.textContent = `Corte: ${formatted}`;
    header.textContent = formatted;
  } else {
    detail.append(renderAbsenceMark("missing", "Sin evidencia", "Sin ejecución completa registrada"));
    header.append(renderAbsenceMark("missing", "Sin evidencia"));
  }
  if (typeof resetDailyMarketPatterns === "function") resetDailyMarketPatterns();
}

function renderAbsenceMark(kind, label, reason) {
  const mark = createElement("span", `absence-mark ${kind}`);
  mark.setAttribute("role", "status");
  mark.append(createElement("span", "absence-mark-icon"));
  mark.append(createElement("span", "absence-mark-label", label));
  if (reason) {
    mark.append(createElement("span", "absence-mark-reason", `· ${reason}`));
    mark.setAttribute("aria-label", `${label}: ${reason}`);
  } else {
    mark.setAttribute("aria-label", label);
  }
  return mark;
}

function renderValueNotApplicableDash(reason = "") {
  const cleanReason = String(reason || "").trim();
  const fullLabel = cleanReason ? `No aplica a este perfil: ${cleanReason}` : "No aplica a este perfil";
  const dash = createElement("span", "mesa-value-dash is-not-applicable", "—");
  dash.setAttribute("aria-label", fullLabel);
  dash.title = fullLabel;
  return dash;
}

function wrapValueAbsenceMark(mark, kind = "", reason = "") {
  if (kind !== "not-applicable") return mark;
  const wrap = createElement("span", "value-absence-slot");
  const cleanReason = String(reason || "").trim();
  const accessible = cleanReason ? `No aplica a este perfil: ${cleanReason}` : "No aplica a este perfil";
  wrap.title = accessible;
  const visible = createElement("span", "value-dash-visible", "—");
  visible.setAttribute("aria-hidden", "true");
  mark.setAttribute("aria-label", accessible);
  wrap.append(visible, mark);
  return wrap;
}

const CAZATIBURONES_NOTIFICATION_METRIC_LABELS = Object.freeze({
  "cazatiburones.institutional.declared_position_value_weight": "Peso declarado de posición 13F",
  "cazatiburones.institutional.declared_option_position_value_weight": "Peso declarado en opciones 13F",
  "cazatiburones.institutional.delta_reported_shares": "Variación declarada de acciones 13F",
  "cazatiburones.institutional.delta_reported_fair_value": "Variación declarada de valor razonable 13F",
  "cazatiburones.institutional.reported_shares_delta_ratio": "Variación porcentual de acciones 13F",
  "cazatiburones.institutional.delta_option_underlying_shares": "Variación de subyacentes en opciones 13F",
  "cazatiburones.institutional.delta_option_fair_value": "Variación de valor en opciones 13F",
  "cazatiburones.insider.holding_delta_ratio": "Variación de tenencia declarada (insider)",
  "cazatiburones.beneficial.delta_percent_of_class": "Variación de porcentaje de clase (13D/13G)",
  "cazatiburones.beneficial.delta_shares_beneficially_owned": "Variación de acciones declaradas (13D/13G)",
});

const CAZATIBURONES_NOTIFICATION_RULE_LABELS = Object.freeze({
  "institutional-position-entry": "Aparición de posición declarada 13F",
  "institutional-position-exit": "Salida de posición declarada 13F",
  "institutional-position-concentration": "Concentración de posición declarada 13F",
  "institutional-robust-percentile-high": "Percentil robusto elevado 13F",
  "insider-acquisition-declared": "Adquisición declarada (insider, código A)",
  "insider-disposition-declared": "Disposición declarada (insider, código D)",
  "insider-holding-increased": "Incremento de tenencia declarada (insider)",
  "insider-holding-reduced": "Reducción de tenencia declarada (insider)",
  "insider-clustered-activity": "Agrupación temporal de transacciones (insider)",
  "insider-filing-delay-beyond-threshold": "Demora de presentación declarada (insider)",
  "beneficial-threshold-appearance": "Aparición de umbral 13D/13G",
  "beneficial-threshold-exit": "Salida de umbral 13D/13G",
  "beneficial-percent-increase": "Incremento de porcentaje de clase (13D/13G)",
  "beneficial-percent-increased": "Incremento de porcentaje de clase (13D/13G)",
  "beneficial-percent-decrease": "Reducción de porcentaje de clase (13D/13G)",
  "beneficial-percent-reduced": "Reducción de porcentaje de clase (13D/13G)",
  "beneficial-shares-increased": "Incremento de acciones beneficiarias (13D/13G)",
  "beneficial-shares-reduced": "Reducción de acciones beneficiarias (13D/13G)",
});

function formatCazatiburonesNotificationValue(notification) {
  if (!notification || notification.value === null || notification.value === undefined) return "";
  const unit = String(notification.unit || "").trim();
  const metricKey = String(notification.metric_key || "").trim();
  const raw = String(notification.value).trim();
  if (!raw) return "";
  if (unit === "boolean") return raw === "true" || raw === "1" ? "Declarada" : "No";
  if (unit === "ratio") {
    const isWeight = metricKey.includes("weight") || metricKey.includes("concentration") || metricKey.includes("percentile");
    if (typeof formatDecimalPercentFromRatio === "function") {
      return formatDecimalPercentFromRatio(raw, { decimals: 2, signed: !isWeight });
    }
    return raw;
  }
  if (unit === "percentage_points") {
    return typeof formatSignedPercentagePoints === "function" ? formatSignedPercentagePoints(raw) : `${raw} pp`;
  }
  if (unit === "USD") {
    if (typeof formatCompactDecimalWithUnit === "function") {
      return formatCompactDecimalWithUnit(raw, { currency: "USD", decimals: 2 });
    }
    return `${raw} USD`;
  }
  if (unit === "shares") {
    return typeof formatDecimalRatio === "function" ? `${formatDecimalRatio(raw, 0)} acc.` : `${raw} acc.`;
  }
  if (typeof formatDecimalRatio === "function") {
    const formatted = formatDecimalRatio(raw, 2, { trimTrailingZeros: true });
    return unit ? `${formatted} ${unit}` : formatted;
  }
  return unit ? `${raw} ${unit}` : raw;
}

function describeCazatiburonesNotice(notification, family = notification?.family) {
  const resolvedFamily = family === "institutional" ? "institutional" : "activity";
  const metricKey = String(notification?.metric_key || "").trim();
  const ruleId = String(notification?.rule_id || "").trim();
  const payload = notification?.payload && typeof notification.payload === "object" ? notification.payload : null;
  const label = CAZATIBURONES_NOTIFICATION_METRIC_LABELS[metricKey]
    || CAZATIBURONES_NOTIFICATION_RULE_LABELS[ruleId]
    || payload?.rule_name_es
    || payload?.operating_title
    || notification?.title
    || (resolvedFamily === "institutional" ? "Declaración institucional" : "Actividad declarada");
  const formattedValue = formatCazatiburonesNotificationValue(notification);
  const managerName = String(notification?.manager_name || payload?.manager_name || "").trim();
  const managerCik = String(notification?.manager_cik || "").trim();
  const participantCik = String(notification?.participant_cik || "").trim();
  const actor = managerName || (managerCik ? `CIK ${managerCik}` : participantCik ? `CIK ${participantCik}` : "");
  const priorPeriod = String(notification?.prior_report_period || "").trim();
  const reportPeriod = String(notification?.report_period || "").trim();
  const period = priorPeriod && reportPeriod
    ? `${priorPeriod} → ${reportPeriod}`
    : (reportPeriod || priorPeriod || "");
  const title = formattedValue ? `${label} (${formattedValue})` : label;
  const assetLabel = typeof assetDisplayLabel === "function" && notification?.asset_id
    ? assetDisplayLabel(notification.asset_id)
    : String(notification?.asset_id || "");
  const summaryParts = [assetLabel, actor, period].filter(Boolean);
  return Object.freeze({
    family: resolvedFamily,
    familyLabel: resolvedFamily === "institutional" ? "Institucional 13F" : "Actividad declarada",
    title,
    label,
    formattedValue,
    actor,
    period,
    assetLabel,
    subtitle: summaryParts.join(" · "),
    metricKey,
    ruleId,
  });
}

function translated(value, dictionary, fallback = value) {
  return dictionary[value] || fallback;
}

function setMessage(message, isError = false) {
  const target = byId("global-message");
  target.textContent = message;
  target.classList.toggle("error", isError);
  target.classList.toggle("hidden", !message);
}

function badge(target, value, tone) {
  target.textContent = value;
  target.className = `badge ${tone}`;
}

function statusTone(value) {
  if (["ready", "succeeded", "complete", "available", "valid"].includes(value)) return "good";
  if (["running", "partial", "incomplete"].includes(value)) return "warn";
  if (["failed", "degraded", "unavailable", "not_found"].includes(value)) return "bad";
  return "neutral";
}

function formatInstant(value, timeZone = DEFAULT_TIME_ZONE) {
  if (!value) return "Sin registro";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.valueOf())) return value;
  try {
    return new Intl.DateTimeFormat(LOCALE, {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone,
    }).format(parsed);
  } catch (error) {
    if (error instanceof RangeError) return formatInstant(value, DEFAULT_TIME_ZONE);
    throw error;
  }
}

function formatCalendarDate(value) {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.valueOf())) return value;
  return new Intl.DateTimeFormat(LOCALE, {
    day: "2-digit",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(parsed);
}

function formatMarketTimestamp(value) {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.valueOf())) return value;
  return new Intl.DateTimeFormat(LOCALE, {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    timeZone: "UTC",
  }).format(parsed);
}

function marketResolution(value) {
  return MARKET_RESOLUTION_PRESENTATION[value] || MARKET_RESOLUTION_PRESENTATION.daily;
}

function formatMarketInterval(point) {
  const intraday = BTC_INTRADAY_INTERVAL_VALUES.has(point.resolution);
  const end = intraday
    ? formatMarketTimestamp(point.timestamp)
    : formatCalendarDate(point.timestamp);
  const interval =
    !point.period_start_timestamp || point.period_start_timestamp === point.timestamp
      ? end
      : `${intraday ? formatMarketTimestamp(point.period_start_timestamp) : formatCalendarDate(point.period_start_timestamp)}–${end}`;
  if (point.interval_complete === false) return `${interval} · Incompleto`;
  return point.calendar_interval_closed ? interval : `${interval} · En curso`;
}

function numericValue(value) {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function formatNumber(value, options = {}) {
  const parsed = numericValue(value);
  if (parsed === null) return String(value ?? "—");
  return new Intl.NumberFormat(LOCALE, options).format(parsed);
}

function formatInteger(value) {
  return formatNumber(value, { maximumFractionDigits: 0 });
}

function formatScore(value) {
  return formatDecimalScore(value, 1);
}

function formatConfidence(value) {
  return formatDecimalPercentFromRatio(value, { decimals: 1, signed: false, trimZeroDecimals: true });
}

function formatMetricValue(metric) {
  const presentation = METRIC_PRESENTATION[metric.metric_key];
  const kind = presentation?.kind;
  const parsed = parseDecimalValueForDisplay(metric.value);
  if (!parsed) return `${metric.value} ${metric.unit}`;
  if (kind === "percentage") {
    return formatDecimalPercentFromRatio(metric.value, { decimals: 2, signed: false });
  }
  if (kind === "multiple") {
    return formatDecimalMultiple(metric.value, 2);
  }
  if (kind === "currency" || metric.unit === "USD") {
    return formatDecimalPrice(metric.value, "USD");
  }
  return `${formatDecimalRatio(metric.value, 4, { trimTrailingZeros: true })} ${metric.unit}`;
}

function metricContext(metric) {
  const parameters = metric.parameters || {};
  const parts = [];
  if (parameters.window) {
    const windowLabel = Number(parameters.window) === 1
      ? "1 día con datos"
      : `${parameters.window} días con datos`;
    parts.push(`Ventana: ${windowLabel}`);
  }
  if (parameters.comparison === "year_over_year") parts.push("Comparación interanual");
  if (parameters.comparison === "same_period") parts.push("Mismo período");
  if (parameters.fiscal_period && parameters.fiscal_year) {
    parts.push(`${parameters.fiscal_period} · FY ${parameters.fiscal_year}`);
  }
  return parts.join(" · ") || "Cálculo determinista";
}

function formatAge(days) {
  if (!Number.isInteger(days) || days < 0) return "—";
  if (days === 0) return "Hoy";
  if (days === 1) return "Hace 1 día";
  return `Hace ${formatInteger(days)} días`;
}

function formatCurrency(value, currency = "USD") {
  return formatDecimalPrice(value, currency);
}

function formatCompactVolume(value) {
  return formatCompactDecimalWithUnit(value, { decimals: 1 });
}

function formatMarketVolume(value, { compact = false, includeUnit = true } = {}) {
  const presentation = marketAssetPresentation();
  const formatted = compact
    ? formatCompactVolume(value)
    : presentation.volumeUnit === "BTC"
      ? formatDecimalRatio(value, 2, { trimTrailingZeros: true })
      : formatInteger(value);
  return includeUnit ? `${formatted} ${presentation.volumeLabel}` : formatted;
}

function formatRangeChange(value) {
  return formatDecimalPercentFromRatio(value, { decimals: 2, signed: true });
}

function setSignedPercentage(target, value, title) {
  const parsed = parseDecimalValueForDisplay(value);
  target.textContent = parsed === null ? "—" : formatDecimalPercentFromRatio(value, { decimals: 2, signed: true });
  const tone = !parsed || parsed.sign === 0 ? "neutral" : parsed.sign > 0 ? "positive" : "negative";
  target.className = `stat-move ${tone}`;
  target.title = value === null || value === undefined ? "" : `${title}: ${formatExactDecimalText(value)}`;
  if (value !== null && value !== undefined) {
    target.setAttribute("aria-label", `${title}: ${target.textContent} (exacto ${formatExactDecimalText(value)})`);
  } else {
    target.removeAttribute("aria-label");
  }
}

function formatMultiple(value) {
  return formatDecimalMultiple(value, 2);
}

function formatUnsignedPercentage(value, decimals = 2) {
  return formatDecimalPercentFromRatio(value, { decimals, signed: false });
}

function localizedIssue(issue) {
  if (issue.endsWith(": latest scheduled job failed")) {
    return `${issue.slice(0, -": latest scheduled job failed".length)}: falló la actualización más reciente`;
  }
  if (issue.endsWith(": daily retry budget exhausted")) {
    return `${issue.slice(0, -": daily retry budget exhausted".length)}: se agotaron los reintentos diarios`;
  }
  if (issue.endsWith(": prior scheduled job failed")) {
    return `${issue.slice(0, -": prior scheduled job failed".length)}: falló la actualización anterior`;
  }
  if (issue.endsWith(": interrupted scheduled job")) {
    return `${issue.slice(0, -": interrupted scheduled job".length)}: actualización interrumpida`;
  }
  if (issue.endsWith(": provider check is stale")) {
    return `${issue.slice(0, -": provider check is stale".length)}: evidencia desactualizada`;
  }
  if (issue.endsWith(": latest coverage is incomplete")) {
    return `${issue.slice(0, -": latest coverage is incomplete".length)}: cobertura incompleta`;
  }
  if (issue === "operational alert monitor could not persist its result") {
    return "El monitor de alertas no pudo guardar su evaluación.";
  }
  return ISSUE_TRANSLATIONS.get(issue) || issue;
}

function currentViewContext() {
  return {
    schemaVersion: "local-view-context-v1",
    workspaceId: currentWorkspaceId,
    release: readRuntimeGeneration,
    board: (location.hash || "#mesa").replace(/^#/, "") || "mesa",
    assetId: selectedMarketAsset,
    knownAt: byId("report-known-at") ? byId("report-known-at").value.trim() : "",
    frequency: selectedFundamentalFrequency,
    capturedAt: new Date().toISOString(),
  };
}

function readViewContexts() {
  try {
    const raw = sessionStorage.getItem(VIEW_CONTEXT_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((item) => item && item.schemaVersion === "local-view-context-v1");
  } catch (error) {
    return [];
  }
}

function persistViewContext(context = currentViewContext()) {
  try {
    const entries = readViewContexts().filter(
      (item) => !(item.board === context.board && item.assetId === context.assetId),
    );
    entries.push(context);
    while (entries.length > VIEW_CONTEXT_MAX_ENTRIES) entries.shift();
    const encoded = JSON.stringify(entries);
    if (new TextEncoder().encode(encoded).length > VIEW_CONTEXT_MAX_BYTES) return false;
    sessionStorage.setItem(VIEW_CONTEXT_STORAGE_KEY, encoded);
    return true;
  } catch (error) {
    return false;
  }
}

function restoreLastViewContext() {
  const entries = readViewContexts();
  return entries.length ? entries[entries.length - 1] : null;
}

function clearViewContext() {
  try {
    sessionStorage.removeItem(VIEW_CONTEXT_STORAGE_KEY);
  } catch (error) {
    // Session persistence is optional; the current view remains authoritative.
  }
}

function showPreviousCutNotice(context) {
  if (!context || !context.knownAt) return;
  const element = byId("global-message");
  if (!element) return;
  element.textContent = `Datos al ${context.knownAt}. Actualizando el corte actual…`;
  element.classList.remove("hidden", "error");
  element.dataset.viewContextNotice = "true";
}

function clearPreviousCutNotice() {
  const element = byId("global-message");
  if (!element || element.dataset.viewContextNotice !== "true") return;
  element.textContent = "";
  element.classList.add("hidden");
  delete element.dataset.viewContextNotice;
}

function updateReadRuntimeContext(payload) {
  if (!payload || typeof payload !== "object") return;
  const previousWorkspaceId = currentWorkspaceId;
  const previousGeneration = readRuntimeGeneration;
  if (typeof payload.workspace_id === "string" && payload.workspace_id.trim()) {
    currentWorkspaceId = payload.workspace_id.trim();
  }
  const runtime = payload.read_runtime;
  if (runtime && typeof runtime.generation === "string" && runtime.generation.trim()) {
    readRuntimeGeneration = runtime.generation.trim();
  }
  const workspaceChanged =
    previousWorkspaceId !== null
    && currentWorkspaceId !== null
    && previousWorkspaceId !== currentWorkspaceId;
  const generationChanged =
    previousGeneration !== null
    && readRuntimeGeneration !== null
    && previousGeneration !== readRuntimeGeneration;
  if (workspaceChanged || generationChanged) {
    if (typeof clearViewPreviews === "function") clearViewPreviews();
    if (typeof invalidateNavigationDependencies === "function") {
      invalidateNavigationDependencies(
        workspaceChanged ? "workspace_change" : "generation_change",
        {
          workspaceId: currentWorkspaceId,
          generation: readRuntimeGeneration,
        },
      );
    }
  }
}

function buildViewPreviewKey(endpointOrDescriptor, extraParams = {}) {
  const isDescriptor = endpointOrDescriptor && typeof endpointOrDescriptor === "object";
  const endpoint = isDescriptor ? endpointOrDescriptor.endpoint : endpointOrDescriptor;
  const params = isDescriptor
    ? {
        ...(endpointOrDescriptor.params || {}),
        assetId: endpointOrDescriptor.assetId,
        knownAt: endpointOrDescriptor.knownAt,
        workspaceId: endpointOrDescriptor.workspaceId,
        generation: endpointOrDescriptor.generation,
      }
    : (extraParams || {});
  const schemaVersion = typeof VIEW_CONTEXT_PREVIEW_SCHEMA_VERSION === "string"
    ? VIEW_CONTEXT_PREVIEW_SCHEMA_VERSION
    : "local-view-preview-v2";
  const cleanEndpoint = String(endpoint || "").trim();
  const assetId = String(params.assetId ?? selectedMarketAsset ?? "").trim();
  const knownAt = String(params.knownAt ?? (byId("report-known-at")?.value?.trim() || "")).trim();
  const workspace = String(params.workspaceId ?? currentWorkspaceId ?? "workspace-uninitialized").trim();
  const generation = String(params.generation ?? readRuntimeGeneration ?? "generation-uninitialized").trim();
  const normalizedPairs = Object.keys(params || {})
    .filter((k) => !["assetId", "knownAt", "workspaceId", "generation"].includes(k))
    .sort()
    .map((k) => `${k}=${String(params[k] ?? "").trim()}`);
  return [
    schemaVersion,
    `ws=${workspace}`,
    `gen=${generation}`,
    `endpoint=${cleanEndpoint}`,
    `asset=${assetId}`,
    `known_at=${knownAt}`,
    ...normalizedPairs,
  ].join("|");
}

function clearViewPreviews() {
  try {
    const names = [];
    for (let index = 0; index < sessionStorage.length; index += 1) {
      const name = sessionStorage.key(index);
      if (name && name.startsWith(VIEW_CONTEXT_PREVIEW_PREFIX)) names.push(name);
    }
    for (const name of names) {
      sessionStorage.removeItem(name);
    }
  } catch (error) {
    // Session preview cleanup is best-effort.
  }
}

function rememberViewPreview(key, payload) {
  try {
    const schemaVersion = typeof VIEW_CONTEXT_PREVIEW_SCHEMA_VERSION === "string"
      ? VIEW_CONTEXT_PREVIEW_SCHEMA_VERSION
      : "local-view-preview-v2";
    const maxSingleBytes = typeof VIEW_CONTEXT_PREVIEW_MAX_BYTES === "number"
      ? VIEW_CONTEXT_PREVIEW_MAX_BYTES
      : 1536 * 1024;
    const maxTotalBytes = typeof VIEW_CONTEXT_PREVIEW_TOTAL_MAX_BYTES === "number"
      ? VIEW_CONTEXT_PREVIEW_TOTAL_MAX_BYTES
      : 2 * 1024 * 1024;
    const maxEntries = typeof VIEW_CONTEXT_PREVIEW_MAX_ENTRIES === "number"
      ? VIEW_CONTEXT_PREVIEW_MAX_ENTRIES
      : 5;
    const seq = typeof viewPreviewSequence === "number" ? (viewPreviewSequence += 1) : Date.now();
    const encoded = JSON.stringify({
      schemaVersion,
      key,
      workspaceId: currentWorkspaceId,
      generation: readRuntimeGeneration,
      seq,
      capturedAt: new Date().toISOString(),
      payload,
    });
    const entryBytes = new TextEncoder().encode(encoded).length;
    if (entryBytes > maxSingleBytes || entryBytes > maxTotalBytes) return false;
    const fullStorageKey = VIEW_CONTEXT_PREVIEW_PREFIX + key;
    sessionStorage.removeItem(fullStorageKey);
    const existingEntries = [];
    const staleNames = [];
    let currentTotalBytes = 0;
    for (let index = 0; index < sessionStorage.length; index += 1) {
      const name = sessionStorage.key(index);
      if (!name || !name.startsWith(VIEW_CONTEXT_PREVIEW_PREFIX)) continue;
      const raw = sessionStorage.getItem(name) || "";
      let parsed = null;
      try {
        parsed = raw ? JSON.parse(raw) : null;
      } catch {
        parsed = null;
      }
      if (!parsed || parsed.schemaVersion !== schemaVersion) {
        staleNames.push(name);
        continue;
      }
      const bytes = new TextEncoder().encode(raw).length;
      currentTotalBytes += bytes;
      existingEntries.push({
        name,
        bytes,
        seq: typeof parsed.seq === "number" ? parsed.seq : 0,
      });
    }
    for (const staleName of staleNames) {
      sessionStorage.removeItem(staleName);
    }
    existingEntries.sort((a, b) => a.seq - b.seq);
    while (
      existingEntries.length > 0
      && (
        existingEntries.length >= maxEntries
        || currentTotalBytes + entryBytes > maxTotalBytes
      )
    ) {
      const oldest = existingEntries.shift();
      if (oldest) {
        sessionStorage.removeItem(oldest.name);
        currentTotalBytes = Math.max(0, currentTotalBytes - oldest.bytes);
      }
    }
    sessionStorage.setItem(fullStorageKey, encoded);
    return true;
  } catch (error) {
    return false;
  }
}

function loadViewPreview(key) {
  try {
    const schemaVersion = typeof VIEW_CONTEXT_PREVIEW_SCHEMA_VERSION === "string"
      ? VIEW_CONTEXT_PREVIEW_SCHEMA_VERSION
      : "local-view-preview-v2";
    const fullStorageKey = VIEW_CONTEXT_PREVIEW_PREFIX + key;
    const raw = sessionStorage.getItem(fullStorageKey);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || parsed.schemaVersion !== schemaVersion || parsed.key !== key) {
      sessionStorage.removeItem(fullStorageKey);
      return null;
    }
    if (
      parsed.workspaceId
      && currentWorkspaceId
      && parsed.workspaceId !== currentWorkspaceId
    ) {
      sessionStorage.removeItem(fullStorageKey);
      return null;
    }
    if (
      parsed.generation
      && readRuntimeGeneration
      && parsed.generation !== readRuntimeGeneration
    ) {
      sessionStorage.removeItem(fullStorageKey);
      return null;
    }
    return parsed.payload ?? null;
  } catch (error) {
    return null;
  }
}

function parseDecimalString(raw) {
  if (raw === null || raw === undefined) return null;
  const text = String(raw).trim();
  const match = text.match(/^([+-])?(?:(\d+)(?:\.(\d*))?|\.(\d+))$/);
  if (!match) return null;
  const sign = match[1] === "-" ? -1 : 1;
  const rawInt = (match[2] || "0").replace(/^0+(?=\d)/, "");
  const rawFrac = (match[3] || match[4] || "").replace(/0+$/, "");
  const isZero = /^0+$/.test(rawInt) && rawFrac.length === 0;
  return {
    sign: isZero ? 0 : sign,
    intDigits: isZero ? "0" : rawInt,
    fracDigits: isZero ? "" : rawFrac,
  };
}

function compareDecimalStrings(rawA, rawB, direction = "asc") {
  const a = parseDecimalString(rawA);
  const b = parseDecimalString(rawB);
  if (!a && !b) return 0;
  if (!a) return 1;
  if (!b) return -1;
  const orderMul = direction === "desc" ? -1 : 1;
  if (a.sign !== b.sign) return (a.sign < b.sign ? -1 : 1) * orderMul;
  if (a.sign === 0) return 0;
  const dir = a.sign * orderMul;
  if (a.intDigits.length !== b.intDigits.length) {
    return (a.intDigits.length < b.intDigits.length ? -1 : 1) * dir;
  }
  if (a.intDigits !== b.intDigits) {
    return (a.intDigits < b.intDigits ? -1 : 1) * dir;
  }
  const maxFrac = Math.max(a.fracDigits.length, b.fracDigits.length);
  const fa = a.fracDigits.padEnd(maxFrac, "0");
  const fb = b.fracDigits.padEnd(maxFrac, "0");
  if (fa === fb) return 0;
  return (fa < fb ? -1 : 1) * dir;
}

function decimalScalePercent(raw, decimals = 2) {
  const parsed = parseDecimalString(raw);
  if (!parsed) return null;
  const combined = parsed.intDigits + parsed.fracDigits.padEnd(2, "0");
  const extraFrac = parsed.fracDigits.slice(2);
  const intPart = combined.slice(0, parsed.intDigits.length + 2).replace(/^0+(?=\d)/, "") || "0";
  const signPrefix = parsed.sign < 0 ? "-" : "";
  if (decimals <= 0) return `${signPrefix}${intPart}%`;
  const paddedFrac = extraFrac.padEnd(decimals, "0").slice(0, decimals);
  return `${signPrefix}${intPart}.${paddedFrac}%`;
}

function normalizeDecimalInput(raw) {
  if (raw === null || raw === undefined) return null;
  let text;
  if (typeof raw === "number") {
    if (!Number.isFinite(raw)) return null;
    text = Object.is(raw, -0) ? "0" : String(raw);
  } else {
    text = String(raw).trim();
  }
  if (!text) return null;
  const sci = text.match(/^([+-])?(?:(\d+)(?:\.(\d*))?|\.(\d+))[eE]([+-]?\d+)$/);
  if (sci) {
    const signStr = sci[1] === "-" ? "-" : "";
    const intPart = sci[2] || "0";
    const fracPart = sci[3] || sci[4] || "";
    const exp = Number.parseInt(sci[5], 10);
    if (!Number.isFinite(exp)) return null;
    const digits = (intPart + fracPart).replace(/^0+/, "");
    if (!digits) return "0";
    const pointPos = intPart.length + exp;
    if (pointPos <= 0) {
      return `${signStr}0.${"0".repeat(-pointPos)}${digits}`;
    }
    if (pointPos >= digits.length) {
      return `${signStr}${digits}${"0".repeat(pointPos - digits.length)}`;
    }
    return `${signStr}${digits.slice(0, pointPos)}.${digits.slice(pointPos)}`;
  }
  return text;
}

function parseDecimalValueForDisplay(raw) {
  const normalized = normalizeDecimalInput(raw);
  if (normalized === null) return null;
  return parseDecimalString(normalized);
}

function shiftDecimalParts(parsed, shiftLeftCount) {
  if (!parsed || parsed.sign === 0) {
    return { sign: 0, intDigits: "0", fracDigits: "" };
  }
  const allDigits = `${parsed.intDigits}${parsed.fracDigits}`;
  const pointPos = parsed.intDigits.length - shiftLeftCount;
  let nextInt = "0";
  let nextFrac = "";
  if (pointPos <= 0) {
    nextFrac = `${"0".repeat(-pointPos)}${allDigits}`;
  } else if (pointPos >= allDigits.length) {
    nextInt = `${allDigits}${"0".repeat(pointPos - allDigits.length)}`;
  } else {
    nextInt = allDigits.slice(0, pointPos);
    nextFrac = allDigits.slice(pointPos);
  }
  nextInt = nextInt.replace(/^0+(?=\d)/, "") || "0";
  nextFrac = nextFrac.replace(/0+$/, "");
  const isZero = nextInt === "0" && nextFrac.length === 0;
  return {
    sign: isZero ? 0 : parsed.sign,
    intDigits: isZero ? "0" : nextInt,
    fracDigits: isZero ? "" : nextFrac,
  };
}

function addOneToDigitArray(digits) {
  let carry = 1;
  for (let i = digits.length - 1; i >= 0 && carry > 0; i -= 1) {
    const sum = digits[i] + carry;
    if (sum >= 10) {
      digits[i] = sum - 10;
      carry = 1;
    } else {
      digits[i] = sum;
      carry = 0;
    }
  }
  if (carry > 0) digits.unshift(carry);
  return digits;
}

function roundDecimalHalfUpParts(parsed, decimals = 2) {
  const precision = Math.max(0, Number(decimals) || 0);
  if (!parsed || parsed.sign === 0) {
    return {
      sign: 0,
      intDigits: "0",
      fracDigits: "0".repeat(precision),
      isZeroAfterRounding: true,
    };
  }
  const fracPadded = parsed.fracDigits.padEnd(precision + 1, "0");
  const keptFrac = fracPadded.slice(0, precision);
  const nextDigit = Number(fracPadded[precision] || "0");
  let intDigits = parsed.intDigits;
  let outFrac = keptFrac;
  if (nextDigit >= 5) {
    const combined = `${intDigits}${keptFrac}`.split("").map((ch) => Number(ch));
    addOneToDigitArray(combined);
    const splitAt = combined.length - precision;
    intDigits = combined.slice(0, splitAt).join("").replace(/^0+(?=\d)/, "") || "0";
    outFrac = precision > 0 ? combined.slice(splitAt).join("") : "";
  }
  const isZeroAfterRounding = /^0+$/.test(intDigits) && /^0*$/.test(outFrac);
  return {
    sign: isZeroAfterRounding ? 0 : parsed.sign,
    intDigits: isZeroAfterRounding ? "0" : intDigits,
    fracDigits: isZeroAfterRounding ? "0".repeat(precision) : outFrac,
    isZeroAfterRounding,
  };
}

function formatGroupedIntDigits(intDigits) {
  return String(intDigits || "0").replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

function formatExactDecimalText(raw, suffix = "") {
  const normalized = normalizeDecimalInput(raw);
  if (normalized === null) return "—";
  const cleaned = normalized.replace(/^\+/, "");
  return suffix ? `${cleaned} ${suffix}` : cleaned;
}

function formatDecimalPrice(raw, currency = "USD") {
  const parsed = parseDecimalValueForDisplay(raw);
  if (!parsed) return "—";
  const prefix = currency === "USD" ? "$ " : `${currency} `;
  if (parsed.sign === 0) {
    return `${prefix}0.00`;
  }
  if (parsed.intDigits === "0") {
    const rounded = roundDecimalHalfUpParts(parsed, 8);
    if (rounded.isZeroAfterRounding) {
      const signPrefix = parsed.sign < 0 ? "-" : "";
      return `${signPrefix}${prefix}<0.00000001`;
    }
    if (rounded.intDigits !== "0") {
      const signPrefix = rounded.sign < 0 ? "-" : "";
      const carryRounded = roundDecimalHalfUpParts(parsed, 2);
      return `${signPrefix}${prefix}${formatGroupedIntDigits(carryRounded.intDigits)}.${carryRounded.fracDigits}`;
    }
    const signPrefix = rounded.sign < 0 ? "-" : "";
    let trimmedFrac = rounded.fracDigits.replace(/0+$/, "");
    if (trimmedFrac.length < 2) trimmedFrac = rounded.fracDigits.slice(0, 2).padEnd(2, "0");
    return `${signPrefix}${prefix}0.${trimmedFrac}`;
  }
  const rounded = roundDecimalHalfUpParts(parsed, 2);
  const signPrefix = rounded.sign < 0 ? "-" : "";
  return `${signPrefix}${prefix}${formatGroupedIntDigits(rounded.intDigits)}.${rounded.fracDigits}`;
}

function formatDecimalPercentFromRatio(raw, {
  decimals = 2,
  signed = false,
  alreadyPercent = false,
  trimZeroDecimals = false,
} = {}) {
  const parsed = parseDecimalValueForDisplay(raw);
  if (!parsed) return "—";
  const precision = Math.max(0, Number(decimals) || 0);
  if (parsed.sign === 0) {
    if (trimZeroDecimals || precision === 0) return "0%";
    return `0.${"0".repeat(precision)}%`;
  }
  const pctParts = alreadyPercent ? parsed : shiftDecimalParts(parsed, -2);
  const rounded = roundDecimalHalfUpParts(pctParts, precision);
  if (rounded.isZeroAfterRounding) {
    const signPrefix = parsed.sign < 0 ? "-" : (signed ? "+" : "");
    const threshold = precision > 0 ? `0.${"0".repeat(precision - 1)}1` : "1";
    return `${signPrefix}<${threshold}%`;
  }
  const signPrefix = rounded.sign < 0 ? "-" : (signed && rounded.sign > 0 ? "+" : "");
  let fracText = rounded.fracDigits;
  if (trimZeroDecimals && fracText) {
    fracText = fracText.replace(/0+$/, "");
  }
  const fracPart = fracText ? `.${fracText}` : "";
  return `${signPrefix}${formatGroupedIntDigits(rounded.intDigits)}${fracPart}%`;
}

function formatDecimalRatio(raw, decimals = 2, {
  signed = false,
  suffix = "",
  trimTrailingZeros = false,
  minDecimals = 0,
} = {}) {
  const parsed = parseDecimalValueForDisplay(raw);
  if (!parsed) return "—";
  const precision = Math.max(0, Number(decimals) || 0);
  if (parsed.sign === 0) {
    const zeroFrac = precision > 0 && !trimTrailingZeros
      ? `.${"0".repeat(precision)}`
      : (minDecimals > 0 ? `.${"0".repeat(minDecimals)}` : "");
    return `0${zeroFrac}${suffix}`;
  }
  const rounded = roundDecimalHalfUpParts(parsed, precision);
  if (rounded.isZeroAfterRounding) {
    const signPrefix = parsed.sign < 0 ? "-" : (signed ? "+" : "");
    const threshold = precision > 0 ? `0.${"0".repeat(precision - 1)}1` : "1";
    return `${signPrefix}<${threshold}${suffix}`;
  }
  const signPrefix = rounded.sign < 0 ? "-" : (signed && rounded.sign > 0 ? "+" : "");
  let fracText = rounded.fracDigits;
  if (trimTrailingZeros && fracText) {
    fracText = fracText.replace(/0+$/, "");
    if (minDecimals > 0 && fracText.length < minDecimals) {
      fracText = rounded.fracDigits.slice(0, minDecimals).padEnd(minDecimals, "0");
    }
  }
  const fracPart = fracText ? `.${fracText}` : "";
  return `${signPrefix}${formatGroupedIntDigits(rounded.intDigits)}${fracPart}${suffix}`;
}

function formatDecimalMultiple(raw, decimals = 2) {
  return formatDecimalRatio(raw, decimals, { suffix: "×" });
}

function formatDecimalScore(raw, decimals = 1) {
  return formatDecimalRatio(raw, decimals, { suffix: "" });
}

function formatCompactDecimalWithUnit(raw, {
  currency = "",
  unit = "",
  decimals = 1,
} = {}) {
  const parsed = parseDecimalValueForDisplay(raw);
  if (!parsed) return "—";
  const prefix = currency === "USD" ? "$ " : (currency ? `${currency} ` : "");
  if (parsed.sign === 0) {
    return `${prefix}0${unit ? ` ${unit}` : ""}`;
  }
  const digitsLen = parsed.intDigits === "0" ? 0 : parsed.intDigits.length;
  let shiftLeft = 0;
  let compactSuffix = "";
  if (digitsLen >= 10) {
    shiftLeft = 9;
    compactSuffix = " mil M";
  } else if (digitsLen >= 7) {
    shiftLeft = 6;
    compactSuffix = " M";
  } else if (digitsLen >= 4) {
    shiftLeft = 3;
    compactSuffix = " K";
  }
  const scaled = shiftLeft > 0 ? shiftDecimalParts(parsed, shiftLeft) : parsed;
  const rounded = roundDecimalHalfUpParts(scaled, decimals);
  const signPrefix = rounded.sign < 0 ? "-" : "";
  const trimmedFrac = rounded.fracDigits.replace(/0+$/, "");
  const fracPart = trimmedFrac ? `.${trimmedFrac}` : "";
  const unitPart = unit ? ` ${unit}` : "";
  return `${signPrefix}${prefix}${formatGroupedIntDigits(rounded.intDigits)}${fracPart}${compactSuffix}${unitPart}`;
}

let exactDetailReturnFocusElement = null;

function ensureExactDetailDialog() {
  if (typeof document === "undefined") return null;
  let dialog = byId("exact-detail-dialog");
  if (!dialog && document.body && typeof document.createElement === "function") {
    dialog = createElement("dialog", "exact-detail-dialog");
    dialog.id = "exact-detail-dialog";
    dialog.setAttribute("aria-labelledby", "exact-detail-title");
    const header = createElement("div", "exact-detail-header");
    const titleWrap = createElement("div", "exact-detail-title-wrap");
    const title = createElement("h3", "exact-detail-title", "Detalle exacto");
    title.id = "exact-detail-title";
    const subtitle = createElement("p", "exact-detail-subtitle", "");
    subtitle.id = "exact-detail-subtitle";
    titleWrap.append(title, subtitle);
    const closeBtn = createElement("button", "button secondary compact", "Cerrar");
    closeBtn.id = "exact-detail-close";
    closeBtn.type = "button";
    header.append(titleWrap, closeBtn);
    const body = createElement("dl", "exact-detail-list");
    body.id = "exact-detail-list";
    const notes = createElement("div", "exact-detail-notes");
    notes.id = "exact-detail-notes";
    const actions = createElement("div", "exact-detail-actions");
    actions.id = "exact-detail-actions";
    dialog.append(header, body, notes, actions);
    document.body.append(dialog);
  }
  const closeBtn = byId("exact-detail-close");
  if (closeBtn && !closeBtn.dataset?.bound) {
    if (closeBtn.dataset) closeBtn.dataset.bound = "true";
    closeBtn.addEventListener("click", () => closeExactDetailDialog());
  }
  if (dialog && !dialog.dataset?.bound) {
    if (dialog.dataset) dialog.dataset.bound = "true";
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      closeExactDetailDialog();
    });
  }
  return dialog;
}

function closeExactDetailDialog() {
  const dialog = byId("exact-detail-dialog");
  if (dialog) {
    if (typeof dialog.close === "function" && dialog.open) {
      dialog.close();
    } else {
      dialog.open = false;
      dialog.removeAttribute?.("open");
    }
    dialog.classList?.add("hidden");
  }
  const target = exactDetailReturnFocusElement;
  exactDetailReturnFocusElement = null;
  if (target && typeof target.focus === "function") {
    target.focus();
  }
}

function openExactDetailDialog({
  title = "Detalle exacto",
  subtitle = "",
  items = [],
  notes = [],
  actions = [],
  trigger = null,
} = {}) {
  const dialog = ensureExactDetailDialog();
  if (!dialog) return;
  exactDetailReturnFocusElement = trigger || document.activeElement || null;
  const titleEl = byId("exact-detail-title");
  if (titleEl) titleEl.textContent = title;
  const subEl = byId("exact-detail-subtitle");
  if (subEl) {
    subEl.textContent = subtitle || "";
    subEl.classList?.toggle("hidden", !subtitle);
  }
  const listEl = byId("exact-detail-list");
  if (listEl) {
    listEl.replaceChildren();
    for (const item of items) {
      if (!item || !item.label) continue;
      const row = createElement("div", "exact-detail-row");
      row.append(
        createElement("dt", "exact-detail-term", item.label),
        createElement("dd", "exact-detail-value", String(item.value ?? "—")),
      );
      listEl.append(row);
    }
  }
  const notesEl = byId("exact-detail-notes");
  if (notesEl) {
    notesEl.replaceChildren();
    for (const note of notes) {
      if (!note) continue;
      notesEl.append(createElement("p", "exact-detail-note", note));
    }
    notesEl.classList?.toggle("hidden", notesEl.children.length === 0);
  }
  const actionsEl = byId("exact-detail-actions");
  if (actionsEl) {
    actionsEl.replaceChildren();
    for (const act of actions) {
      if (!act || !act.label || typeof act.onClick !== "function") continue;
      const btn = createElement("button", act.primary ? "button primary compact" : "button secondary compact", act.label);
      btn.type = "button";
      btn.addEventListener("click", () => {
        closeExactDetailDialog();
        act.onClick();
      });
      actionsEl.append(btn);
    }
    actionsEl.classList?.toggle("hidden", actionsEl.children.length === 0);
  }
  dialog.classList?.remove("hidden");
  if (typeof dialog.showModal === "function") {
    if (!dialog.open) dialog.showModal();
  } else {
    dialog.open = true;
    dialog.setAttribute?.("open", "open");
  }
  const closeBtn = byId("exact-detail-close");
  if (closeBtn && typeof closeBtn.focus === "function") closeBtn.focus();
}

function clearActiveAssetContextSync(nextPresentation = null) {
  if (activeAssetAbortController) {
    try {
      activeAssetAbortController.abort();
    } catch {}
  }
  activeAssetAbortController = typeof AbortController === "function" ? new AbortController() : null;
  activoBoardRequestSequence += 1;
  marketChartRequestSequence += 1;
  fundamentalTrendRequestSequence += 1;
  fundamentalResearchRequestSequence += 1;
  valuationRequestSequence += 1;
  listedCompanyReportRequest += 1;
  if (typeof cryptoDerivativesRequest === "number") cryptoDerivativesRequest += 1;
  activeAssetSubtabKeys.clear();
  setActiveAssetContextState({
    status: "idle",
    assetId: nextPresentation?.assetId || selectedMarketAsset || null,
    knownAt: byId("report-known-at")?.value?.trim() || "",
    subtab: typeof activeAssetSubtabId === "string" ? activeAssetSubtabId : "mercado",
    requestKey: null,
    reason: null,
    message: null,
  });
  if (marketChartRenderFrame !== null) {
    cancelAnimationFrame(marketChartRenderFrame);
    marketChartRenderFrame = null;
  }
  marketChartPayload = null;
  marketChartViewport = null;
  marketChartDrag = null;
  selectedChartPoint = -1;
  if (typeof setChartBusy === "function") setChartBusy(false);
  if (typeof setFundamentalBusy === "function") setFundamentalBusy(false, { forceReset: true });
  for (const retryId of [
    "chart-retry-button",
    "fundamental-trend-retry-button",
    "fundamental-research-retry-button",
  ]) {
    const rb = byId(retryId);
    if (rb) rb.classList.add("hidden");
  }
  const label = nextPresentation ? `${nextPresentation.symbol} — ${nextPresentation.name}` : "activo";
  const assetPrice = byId("asset-price");
  if (assetPrice) assetPrice.textContent = "—";
  const assetDailyChange = byId("asset-daily-change");
  if (assetDailyChange) {
    assetDailyChange.textContent = "—";
    assetDailyChange.className = "asset-change neutral";
  }
  const assetQuality = byId("asset-quality");
  if (assetQuality) {
    assetQuality.textContent = "—";
    assetQuality.className = "quality-chip hidden";
  }
  const chartHost = byId("market-chart");
  if (chartHost) chartHost.replaceChildren();
  const chartCard = byId("market-chart-card");
  if (chartCard) {
    chartCard.classList.remove("is-empty-state");
    chartCard.setAttribute("aria-busy", "false");
  }
  const chartEmpty = byId("chart-empty");
  if (chartEmpty) {
    chartEmpty.textContent = "";
    chartEmpty.classList.add("hidden");
  }
  if (typeof resetMarketSnapshot === "function") resetMarketSnapshot();
  for (const id of [
    "chart-latest-close",
    "chart-range-change",
    "chart-point-date",
    "chart-point-open",
    "chart-point-high",
    "chart-point-low",
    "chart-point-close",
    "chart-point-sma-5",
    "chart-point-sma-20",
    "chart-point-sma-50",
    "chart-point-bollinger",
    "chart-point-volume",
    "chart-visible-sessions",
    "chart-latest-sma-5",
    "chart-latest-sma-20",
    "chart-latest-sma-50",
  ]) {
    const el = byId(id);
    if (el) el.textContent = "—";
  }
  const chartRangeChange = byId("chart-range-change");
  if (chartRangeChange) chartRangeChange.className = "chart-change neutral";
  const latestDate = byId("chart-latest-date");
  if (latestDate) latestDate.textContent = `Cargando ${label}…`;
  const pointsBody = byId("chart-table-body");
  if (pointsBody) pointsBody.replaceChildren();
  const chartStatus = byId("chart-status");
  if (chartStatus) chartStatus.textContent = `Cargando ${label}…`;
  for (const exportId of [
    "export-market-csv",
    "export-fundamental-csv",
    "export-fundamental-research-csv",
    "export-valuation-json",
    "export-valuation-history-json",
    "export-valuation-history-rule-json",
    "export-annual-horizons-json",
    "export-report-json",
  ]) {
    const exportBtn = byId(exportId);
    if (exportBtn) exportBtn.disabled = true;
  }
  const compactHeader = byId("asset-compact-header");
  if (compactHeader) {
    compactHeader.replaceChildren(
      createElement("p", "asset-compact-loading", `Cargando ${label}…`),
    );
  }
  const marginsChart = byId("fundamental-margins-chart");
  if (marginsChart) marginsChart.replaceChildren();
  if (typeof resetListedCompanyReport === "function") resetListedCompanyReport();
  if (typeof resetValuation === "function") resetValuation();
  if (typeof resetCryptoDerivatives === "function") resetCryptoDerivatives();
  if (typeof resetFundamentalTrend === "function") resetFundamentalTrend();
  if (typeof resetFundamentalResearch === "function") resetFundamentalResearch();
  if (typeof resetAnnualHorizons === "function") {
    resetAnnualHorizons({ clearAnchor: true, clearMetrics: true });
  }
  const fundamentalEmpty = byId("fundamental-empty");
  if (fundamentalEmpty) {
    fundamentalEmpty.textContent = "";
    fundamentalEmpty.classList.add("hidden");
  }
  const fundamentalResearchEmpty = byId("fundamental-research-empty");
  if (fundamentalResearchEmpty) {
    fundamentalResearchEmpty.textContent = "";
    fundamentalResearchEmpty.classList.add("hidden");
  }
}

function resetInvestorOverviewCache() {
  investorOverviewState.contextKey = null;
  investorOverviewState.knownAt = null;
  investorOverviewState.workspaceId = null;
  investorOverviewState.generation = null;
  investorOverviewState.catalogVersion = null;
  investorOverviewState.catalogSha256 = null;
  investorOverviewState.windows = null;
  investorOverviewState.approxBytes = 0;
  investorOverviewState.needsRevalidation = false;
  investorOverviewState.assetFetchedAt?.clear?.();
  investorOverviewState.assetByteSizes.clear();
  investorOverviewState.byAssetId.clear();
}

function markInvestorOverviewForRevalidation() {
  investorOverviewState.needsRevalidation = true;
  investorOverviewState.assetFetchedAt?.clear?.();
}

function sameIsoTimestamp(left, right) {
  const a = String(left || "").trim();
  const b = String(right || "").trim();
  if (!a || !b) return false;
  if (a === b) return true;
  const msA = Date.parse(a);
  const msB = Date.parse(b);
  if (!Number.isFinite(msA) || !Number.isFinite(msB) || msA !== msB) return false;
  const subMs = (value) => {
    const match = /\.(\d+)(?:Z|[+-]\d{2}:\d{2})$/i.exec(value);
    return match ? match[1].slice(3).replace(/0+$/, "") : "";
  };
  return subMs(a) === subMs(b);
}

function isInvestorOverviewAssetFresh(assetId, knownAt, nowMs = Date.now()) {
  if (!investorOverviewState.contextKey || !sameIsoTimestamp(investorOverviewState.knownAt, knownAt)) {
    return false;
  }
  if (investorOverviewState.needsRevalidation) return false;
  const wsId = typeof currentWorkspaceId === "string" ? currentWorkspaceId : null;
  const gen = typeof readRuntimeGeneration === "string" ? readRuntimeGeneration : null;
  if (
    (investorOverviewState.workspaceId || null) !== (wsId || null)
    || (investorOverviewState.generation ?? null) !== (gen ?? null)
  ) {
    return false;
  }
  const fetchedAt = investorOverviewState.assetFetchedAt?.get?.(assetId);
  if (!Number.isFinite(fetchedAt)) return false;
  const windowMs = typeof NAVIGATION_REVALIDATION_WINDOW_MS === "number"
    ? NAVIGATION_REVALIDATION_WINDOW_MS
    : 60_000;
  return nowMs - fetchedAt < windowMs;
}

function getCachedInvestorOverviewAsset(assetId, knownAt, options = {}) {
  if (!investorOverviewState.contextKey || !sameIsoTimestamp(investorOverviewState.knownAt, knownAt)) {
    return null;
  }
  const wsId = typeof currentWorkspaceId === "string" ? currentWorkspaceId : null;
  const gen = typeof readRuntimeGeneration === "string" ? readRuntimeGeneration : null;
  if (
    (investorOverviewState.workspaceId || null) !== (wsId || null)
    || (investorOverviewState.generation ?? null) !== (gen ?? null)
  ) {
    return null;
  }
  if (options.requireFresh && !isInvestorOverviewAssetFresh(assetId, knownAt, options.nowMs ?? Date.now())) {
    return null;
  }
  return investorOverviewState.byAssetId.get(assetId) || null;
}

function approximateJsonBytes(value) {
  try {
    const encoded = JSON.stringify(value) || "";
    if (typeof TextEncoder === "function") return new TextEncoder().encode(encoded).length;
    return encoded.length * 2;
  } catch {
    return 1024;
  }
}

function evictInvestorOverviewAsset(assetId) {
  const oldSize = investorOverviewState.assetByteSizes.get(assetId) || 0;
  investorOverviewState.assetFetchedAt?.delete?.(assetId);
  investorOverviewState.assetByteSizes.delete(assetId);
  investorOverviewState.byAssetId.delete(assetId);
  investorOverviewState.approxBytes = Math.max(0, investorOverviewState.approxBytes - oldSize);
}

function storeInvestorOverviewAsset(asset, fetchedAtMs = Date.now()) {
  const id = asset.asset_id;
  if (investorOverviewState.byAssetId.has(id)) {
    evictInvestorOverviewAsset(id);
  }
  const entryBytes = approximateJsonBytes(asset);
  if (entryBytes > INVESTOR_OVERVIEW_MAX_BYTES) {
    throw new Error("El resumen recibido excede el límite de memoria permitido en la sesión.");
  }
  while (
    investorOverviewState.byAssetId.size >= INVESTOR_OVERVIEW_MAX_SNAPSHOT
    || (
      investorOverviewState.byAssetId.size > 0
      && investorOverviewState.approxBytes + entryBytes > INVESTOR_OVERVIEW_MAX_BYTES
    )
  ) {
    const oldestKey = investorOverviewState.byAssetId.keys().next().value;
    if (!oldestKey) break;
    evictInvestorOverviewAsset(oldestKey);
  }
  investorOverviewState.byAssetId.set(id, asset);
  investorOverviewState.assetByteSizes.set(id, entryBytes);
  investorOverviewState.assetFetchedAt?.set?.(id, fetchedAtMs);
  investorOverviewState.approxBytes += entryBytes;
}

async function fetchInvestorOverviewBatch(assetIds, knownAt, options = {}) {
  if (!Array.isArray(assetIds)) {
    throw new Error("Se esperaba una lista de identificadores de activos válida.");
  }
  const requestKnownAt = String(knownAt || "").trim();
  if (!requestKnownAt) {
    throw new Error("Falta el corte known_at para consultar el resumen.");
  }
  const normalizedIds = [];
  for (const rawId of assetIds) {
    if (typeof rawId !== "string" || !rawId.trim()) {
      throw new Error("El lote contiene un identificador de activo inválido.");
    }
    normalizedIds.push(rawId.trim());
  }
  const uniqueIds = Array.from(new Set(normalizedIds)).sort();
  if (uniqueIds.length === 0) return null;
  const runtimeWsId = typeof currentWorkspaceId === "string" ? currentWorkspaceId : null;
  const runtimeGen = typeof readRuntimeGeneration === "string" ? readRuntimeGeneration : null;
  if (
    !sameIsoTimestamp(investorOverviewState.knownAt, requestKnownAt)
    || (investorOverviewState.workspaceId || null) !== (runtimeWsId || null)
    || (investorOverviewState.generation ?? null) !== (runtimeGen ?? null)
  ) {
    resetInvestorOverviewCache();
  }
  const forceRevalidate = Boolean(options.forceRevalidate || investorOverviewState.needsRevalidation);
  const nowMs = options.nowMs ?? Date.now();
  const missing = uniqueIds.filter(
    (id) => forceRevalidate
      || !investorOverviewState.byAssetId.has(id)
      || !isInvestorOverviewAssetFresh(id, requestKnownAt, nowMs),
  );
  if (missing.length === 0) {
    return {
      schema_version: "investor-overview-v1",
      known_at: investorOverviewState.knownAt,
      catalog_version: investorOverviewState.catalogVersion,
      catalog_sha256: investorOverviewState.catalogSha256,
      windows: investorOverviewState.windows,
      assets: uniqueIds.map((id) => investorOverviewState.byAssetId.get(id)).filter(Boolean),
    };
  }
  for (let i = 0; i < missing.length; i += INVESTOR_OVERVIEW_BATCH_SIZE) {
    if (options.signal?.aborted) throw createAbortError();
    const expectedCatalogSha = investorOverviewState.catalogSha256;
    const chunk = missing.slice(i, i + INVESTOR_OVERVIEW_BATCH_SIZE);
    const chunkSet = new Set(chunk);
    const params = new URLSearchParams({ known_at: requestKnownAt });
    for (const id of chunk) params.append("asset_id", id);
    const payload = await api(`/api/v1/investor-overview?${params.toString()}`, options);
    if (options.signal?.aborted) throw createAbortError();
    if (!payload || payload.schema_version !== "investor-overview-v1") {
      throw new Error("Contrato incompatible recibido en investor-overview-v1.");
    }
    if (!sameIsoTimestamp(payload.known_at, requestKnownAt)) {
      throw new Error("La respuesta de investor-overview no coincide con el corte solicitado.");
    }
    const currentUiCut = byId("report-known-at")?.value?.trim();
    if (options.respectUiCut !== false && currentUiCut && !sameIsoTimestamp(currentUiCut, requestKnownAt)) {
      throw createAbortError("Corte modificado durante la consulta de Mesa.");
    }
    const assets = Array.isArray(payload.assets) ? payload.assets : null;
    if (!assets) {
      throw new Error("La respuesta de investor-overview no incluyó una lista de activos válida.");
    }
    const seenInChunk = new Set();
    for (const asset of assets) {
      const returnedId = typeof asset?.asset_id === "string" ? asset.asset_id : "";
      if (!returnedId || !chunkSet.has(returnedId) || seenInChunk.has(returnedId)) {
        throw new Error("El lote recibido contiene activos inesperados o duplicados.");
      }
      seenInChunk.add(returnedId);
    }
    if (seenInChunk.size !== chunk.length) {
      throw new Error("Faltaron activos solicitados en el lote de resumen.");
    }
    if (
      expectedCatalogSha &&
      payload.catalog_sha256 !== expectedCatalogSha
    ) {
      resetInvestorOverviewCache();
      throw new Error("El catálogo cambió durante la carga; recarga Mesa para mantener consistencia.");
    }
    if (investorOverviewState.knownAt && !sameIsoTimestamp(investorOverviewState.knownAt, requestKnownAt)) {
      resetInvestorOverviewCache();
    }
    investorOverviewState.knownAt = payload.known_at;
    const nextWsId = typeof currentWorkspaceId === "string" ? currentWorkspaceId : null;
    const nextGen = typeof readRuntimeGeneration === "string" ? readRuntimeGeneration : null;
    investorOverviewState.workspaceId = nextWsId || null;
    investorOverviewState.generation = nextGen ?? null;
    investorOverviewState.catalogVersion = payload.catalog_version;
    investorOverviewState.catalogSha256 = payload.catalog_sha256;
    investorOverviewState.windows = payload.windows;
    investorOverviewState.contextKey = `${payload.known_at}|${payload.catalog_sha256}|${investorOverviewState.workspaceId || ""}|${investorOverviewState.generation ?? ""}`;
    const storedAtMs = options.nowMs ?? Date.now();
    for (const asset of assets) {
      storeInvestorOverviewAsset(asset, storedAtMs);
    }
  }
  investorOverviewState.needsRevalidation = false;
  return {
    schema_version: "investor-overview-v1",
    known_at: investorOverviewState.knownAt,
    catalog_version: investorOverviewState.catalogVersion,
    catalog_sha256: investorOverviewState.catalogSha256,
    windows: investorOverviewState.windows,
    assets: uniqueIds.map((id) => investorOverviewState.byAssetId.get(id)).filter(Boolean),
  };
}

function api(path, options = {}) {
  const makeAbortError = () => {
    const error = new Error("La consulta fue cancelada.");
    error.name = "AbortError";
    return error;
  };
  const runFetch = async (fetchOptions = {}) => {
    const response = await fetch(path, {
      cache: "no-store",
      headers: { "Content-Type": "application/json", ...(fetchOptions.headers || {}) },
      ...fetchOptions,
    });
    const rawText = typeof response.text === "function"
      ? await response.text()
      : JSON.stringify(await response.json());
    let payload = null;
    if (rawText) {
      try {
        payload = JSON.parse(rawText);
      } catch {
        payload = null;
      }
    }
    if (!response.ok) {
      const error = payload?.error || {};
      const message = ERROR_MESSAGES[error.code] || error.message || `Error HTTP ${response.status}`;
      const failure = new Error(message);
      failure.code = error.code;
      failure.status = response.status;
      throw failure;
    }
    if (payload === null) {
      throw new Error("La respuesta del servidor no es JSON válido.");
    }
    return payload;
  };

  const method = String(options.method || "GET").toUpperCase();
  const consumerSignal = options.signal || null;
  if (consumerSignal?.aborted) {
    return Promise.reject(makeAbortError());
  }
  const canCoalesce = method === "GET" && options.dedupe !== false;
  if (!canCoalesce) {
    return runFetch(options);
  }

  let entry = apiInFlightRequests.get(path);
  if (!entry) {
    const sharedController = typeof AbortController === "function" ? new AbortController() : null;
    const consumers = new Set();
    const fetchOptions = { ...options };
    if (sharedController) {
      fetchOptions.signal = sharedController.signal;
    } else {
      delete fetchOptions.signal;
    }
    const promise = runFetch(fetchOptions);
    entry = { promise, controller: sharedController, consumers };
    apiInFlightRequests.set(path, entry);
    promise.finally(() => {
      if (apiInFlightRequests.get(path) === entry) {
        apiInFlightRequests.delete(path);
      }
    }).catch(() => {});
  }

  return new Promise((resolve, reject) => {
    let settled = false;
    const consumerToken = Symbol("api-consumer");
    entry.consumers.add(consumerToken);
    const cleanup = () => {
      entry.consumers.delete(consumerToken);
      if (consumerSignal && onAbort) {
        consumerSignal.removeEventListener("abort", onAbort);
      }
    };
    const onAbort = () => {
      if (settled) return;
      settled = true;
      cleanup();
      if (entry.consumers.size === 0) {
        if (apiInFlightRequests.get(path) === entry) {
          apiInFlightRequests.delete(path);
        }
        try {
          entry.controller?.abort();
        } catch {}
      }
      reject(makeAbortError());
    };
    if (consumerSignal) {
      consumerSignal.addEventListener("abort", onAbort, { once: true });
    }
    entry.promise.then(
      (value) => {
        if (settled) return;
        settled = true;
        cleanup();
        resolve(value);
      },
      (error) => {
        if (settled) return;
        settled = true;
        cleanup();
        reject(error);
      },
    );
  });
}

function setButtonBusy(button, busy, busyLabel, idleLabel) {
  button.disabled = busy;
  button.setAttribute("aria-busy", String(busy));
  if (!button.classList.contains("icon-button")) {
    button.textContent = busy ? busyLabel : idleLabel;
  }
}
