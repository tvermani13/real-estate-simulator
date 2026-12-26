export type StrDeal = {
  name:string; address:string; strategy:"investment"|"hybrid";
  property_price:number; down_payment_pct:number; mortgage_apr:number; loan_term_years:number;
  closing_cost_pct:number; furnishings:number; cash_reserve:number;
  annual_gross_revenue:number; revenue_source:"assumption"|"market_average"|"licensed_property_forecast"|"actual_operations";
  forecast_as_of:string|null; comparable_count:number; forecast_snapshot_id?:string|null;
  monthly_calendar_days?:number[]|null; hoa_annual?:number;
  regulatory_evidence?:GateEvidence|null; hoa_evidence?:GateEvidence|null;
  monthly_gross_revenue:number[]|null; owner_nights:number; owner_nights_by_month:number[]|null;
  property_tax_annual:number; insurance_annual:number; utilities_annual:number;
  property_services_annual:number; repairs_capex_annual:number; management_pct:number;
  platform_pct:number; turnovers_pct:number; regulatory_gate:"unknown"|"verified"|"blocked";
  hoa_gate:"unknown"|"verified"|"blocked"; refinance_after_months:number;
  refinance_apr:number; refinance_fees:number;
};
export type StrResults = {
  annual_gross_before_owner_use:number; foregone_owner_revenue:number;
  annual_gross_after_owner_use:number; annual_fixed_operating_costs:number;
  annual_variable_operating_costs:number; annual_noi:number;
  annual_debt_service:number; annual_cash_flow:number; downside_cash_flow:number;
  upside_cash_flow:number; debt_service_coverage:number|null;
  cap_rate:number; cash_on_cash:number|null; capital_required_including_reserves:number;
  break_even_gross_before_owner_use:number|null; future_refinanced_annual_cash_flow:number;
  refinance_remaining_principal:number; refinance_remaining_term_months:number;
  refinance_annual_payment_savings:number; refinance_cost_payback_years:number|null;
  screening_status:"blocked"|"research_only"|"meets_financial_screen"|"below_financial_screen";
  warnings:string[];
};
export type StrScenario={id:string;name:string;deal:StrDeal;created_at:string;updated_at:string};

export type GateEvidence = {
  status:"unknown"|"verified"|"blocked"; document_reference?:string|null;
  authority?:string|null; checked_on?:string|null; valid_until?:string|null; notes?:string;
};
export type ForecastProperty = {
  address:string; property_type:string; bedrooms:number; bathrooms:number; provider_property_id:string;
};
export type LicensedForecast = {
  property:ForecastProperty; provider:string; source_url:string; attribution:string;
  license_reference:string; data_version:string; as_of:string; generated_at:string;
  retention_until:string; methodology:string;
  months:{month:string;gross_revenue:number;adr:number|null;occupancy:number|null;available_nights:number|null}[];
  comparables:{provider_property_id:string;source_url:string;property_type:string;bedrooms:number;bathrooms:number;
    distance_miles:number;gross_revenue:number;period_start:string;period_end:string;owner_blocked_nights:number;exclusion_reason:string|null}[];
};
export type ForecastResult = {
  status:"available"|"unavailable"|"stale"|"insufficient_evidence"|"property_mismatch"|"license_expired";
  reason:string; snapshot_id:string|null; imported_at:string|null; qualified_comparable_count:number;
  forecast:LicensedForecast|null;
};
export type PropertyEligibility = {property:ForecastProperty;municipality:GateEvidence;hoa:GateEvidence};
export type AcquisitionSearchInput = {name:string;criteria:Partial<SearchCriteria>;deal_template:StrDeal;enabled:boolean};
export type AcquisitionSearch = AcquisitionSearchInput & {id:string;created_at:string;updated_at:string;last_scanned_at:string|null};
export type AcquisitionCandidate = {
  listing:PropertyListing;forecast_status:string;forecast_reason:string;snapshot_id:string|null;
  provider_attribution:string|null;forecast_as_of:string|null;municipality:GateEvidence;hoa:GateEvidence;
  status:string;reasons:string[];underwriting:StrResults|null;rank:number|null;
};
export type AcquisitionRun = {id:string;search_id:string;scanned_at:string;status:string;detail:string;candidates:AcquisitionCandidate[]};

export type MacroResponse = {
  sofr: { series_id: string; date: string | null; value: number | null };
  effr: { series_id: string; date: string | null; value: number | null };
  source: "market_hub" | "fred" | "fallback";
};

export type SmartVaultSnapshotProvenance = {
  snapshot_id: string;
  contract_version: string;
  as_of: string;
  currency: string;
  synced_at: string;
  unknown_fields: string[];
  overridden_fields: string[];
  imported_values: Record<string, number>;
  coverage: Record<string, unknown>;
};

export type SmartVaultStatus = {
  configured: boolean;
  has_server_token: boolean;
  last_snapshot_id: string | null;
  last_snapshot_as_of: string | null;
  last_synced_at: string | null;
};

export type SmartVaultSyncRequest = {
  access_token?: string | null;
  preserve_overrides?: boolean;
  apply_cashflow?: boolean;
};

export type SmartVaultSyncResponse = {
  profile: FinancialProfile;
  snapshot_id: string;
  as_of: string;
  updated_fields: string[];
  preserved_override_fields: string[];
  unknown_fields: string[];
};

export type ScenarioARequest = {
  portfolio: {
    total_portfolio_value: number;
    weighted_average_cost_basis_pct: number;
    historical_volatility_annual: number;
    expected_equity_return_annual: number;
    broker_maintenance_requirement_ltv_max: number;
  };
  deal: {
    property_purchase_price: number;
    down_payment_required: number;
    expected_monthly_rent: number;
    operating_expenses: number;
    expected_annual_appreciation: number;
  };
  capital_gains_tax_rate: number;
};

export type ScenarioAResponse = {
  gross_sale_required: number;
  capital_gains_tax_paid: number;
  estimated_capital_gains_realized: number;
  ten_year_opportunity_cost: number;
};

export type ScenarioBRequest = {
  portfolio: ScenarioARequest["portfolio"];
  deal: ScenarioARequest["deal"];
  loan_amount: number;
  sofr_rate: number;
  broker_spread: number;
};

export type ScenarioBResponse = {
  base: {
    sofr_rate: number;
    annual_rate: number;
    monthly_interest_payment: number;
    net_cashflow_monthly: number;
  };
  stressed: Array<ScenarioBResponse["base"]>;
};

export type RiskRequest = {
  portfolio_value: number;
  loan_amount: number;
  maintenance_ltv_max: number;
  mu_annual: number;
  sigma_annual: number;
  horizons_months: number[];
  runs: number;
};

export type RiskResponse = {
  danger_portfolio_value: number;
  results: Array<{
    horizon_months: number;
    breach_probability: number;
    breach_count: number;
    runs: number;
    ending_value_sample: number[];
    ending_value_percentiles: Record<"p05" | "p25" | "p50" | "p75" | "p95", number>;
    sample_size: number;
  }>;
};

function baseUrl() {
  return process.env.NEXT_PUBLIC_API_BASE_URL ?? "";
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const url = `${baseUrl()}${path}`;
  const res = await fetch(url, {
    ...init,
    headers: { "content-type": "application/json", ...(init?.headers ?? undefined) },
    credentials: "include",
    cache: "no-store",
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    let detail = text;
    try {
      const parsed = JSON.parse(text) as { detail?: string | Array<{ msg?: string }>; error?: { message?: string } };
      detail = typeof parsed.detail === "string"
        ? parsed.detail
        : parsed.error?.message ?? parsed.detail?.map((item) => item.msg).filter(Boolean).join(". ") ?? text;
    } catch {
      // Keep the response text when an upstream does not return JSON.
    }
    throw new ApiError(res.status, detail || `${res.status} ${res.statusText}`);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export class ApiError extends Error {
  constructor(public readonly status: number, message: string) {
    super(message);
    this.name = "ApiError";
  }
}

export type User = {
  id: string;
  name: string;
  email: string;
  created_at: string;
  /** "platform" when the person signed in through the platform: no Hearthline email or password. */
  sign_in?: "legacy" | "platform";
  /** The platform workspace this view belongs to; a change means every private screen is stale. */
  workspace_id?: string | null;
};

export type FinancialProfile = {
  annual_gross_income: number;
  monthly_take_home_income: number;
  monthly_debt_payments: number;
  monthly_living_expenses: number;
  liquid_cash: number;
  taxable_investments: number;
  retirement_assets: number;
  other_assets: number;
  total_liabilities: number;
  credit_score: number;
  risk_tolerance: "conservative" | "balanced" | "growth";
  reserve_months: number;
  primary_down_payment_pct: number;
  investment_down_payment_pct: number;
  mortgage_rate: number;
  mortgage_term_years: number;
  property_tax_rate: number;
  home_insurance_rate: number;
  closing_cost_rate: number;
  primary_hoa_monthly: number;
  investment_vacancy_rate: number;
  investment_management_rate: number;
  investment_maintenance_rate: number;
  investment_capex_rate: number;
  min_dscr: number;
  min_cash_on_cash: number;
  min_monthly_cashflow: number;
  smart_vault_snapshot?: SmartVaultSnapshotProvenance | null;
};

export type PurchaseRange = {
  purpose: "primary" | "investment";
  comfortable_min: number;
  comfortable_max: number;
  stretch_max: number;
  payment_limited_max: number | null;
  cash_limited_max: number;
  monthly_payment_budget: number | null;
  capital_available: number;
  down_payment_pct: number;
  explanation: string;
};

export type AffordabilityResponse = {
  net_worth: number;
  liquid_net_worth: number;
  required_reserves: number;
  investable_cash: number;
  current_back_end_dti: number;
  primary: PurchaseRange;
  investment: PurchaseRange;
  assumptions: string[];
};

export type SearchCriteria = {
  purpose: "primary" | "investment";
  location: string;
  radius_miles: number;
  min_price: number | null;
  max_price: number | null;
  min_bedrooms: number;
  min_bathrooms: number;
  property_types: string[];
  max_days_on_market: number | null;
  down_payment_pct: number | null;
  min_match_score: number;
  min_cap_rate: number | null;
  min_dscr: number | null;
  min_cash_on_cash: number | null;
  min_monthly_cashflow: number | null;
};

export type SavedSearch = {
  id: string;
  name: string;
  criteria: SearchCriteria;
  notifications_enabled: boolean;
  notification_email: string | null;
  created_at: string;
  updated_at: string;
  last_scanned_at: string | null;
};

export type PropertyListing = {
  id: string;
  provider: string;
  address: string;
  city: string;
  state: string;
  zip_code: string | null;
  price: number;
  bedrooms: number;
  bathrooms: number;
  square_feet: number | null;
  property_type: string;
  year_built: number | null;
  hoa_monthly: number | null;
  hoa_source: "unknown" | "demo" | "reported" | "verified";
  days_on_market: number | null;
  listed_date: string | null;
  latitude: number | null;
  longitude: number | null;
  estimated_rent: number | null;
  rent_estimate_source: string | null;
  source_url: string | null;
};

export type PropertyMatch = {
  listing: PropertyListing;
  metrics: {
    monthly_principal_interest: number;
    monthly_taxes: number;
    monthly_insurance: number;
    total_monthly_housing_cost: number | null;
    cash_required: number;
    projected_monthly_rent: number | null;
    noi_monthly: number | null;
    monthly_cashflow: number | null;
    cap_rate: number | null;
    cash_on_cash: number | null;
    dscr: number | null;
  };
  score: number;
  verdict: "strong" | "possible" | "outside_range";
  reasons: string[];
  warnings: string[];
  is_new: boolean;
  last_seen_at: string | null;
  historical: boolean;
};

export type ScanResponse = {
  search: SavedSearch;
  provider: string;
  provider_mode: "demo" | "live";
  scanned_at: string;
  total_scanned: number;
  matches: PropertyMatch[];
  new_match_count: number;
  notification_status: string;
};

export type ProviderStatus = {
  provider: string;
  mode: "demo" | "live";
  configured: boolean;
  detail: string;
  capabilities: string[];
};

export type SavedSimulation = {
  id: string;
  name: string;
  inputs: Record<string, number>;
  created_at: string;
  updated_at: string;
};

export const api = {
  importStrForecast:(body:unknown)=>apiFetch<ForecastResult>("/api/str/forecasts/import",{method:"POST",body:JSON.stringify(body)}),
  strForecast:(id:string)=>apiFetch<ForecastResult>(`/api/str/forecasts/${id}`,{method:"GET"}),
  lookupStrForecast:(body:ForecastProperty)=>apiFetch<ForecastResult>("/api/str/forecasts/lookup",{method:"POST",body:JSON.stringify(body)}),
  saveStrEligibility:(body:PropertyEligibility)=>apiFetch<PropertyEligibility>("/api/str/eligibility",{method:"PUT",body:JSON.stringify(body)}),
  strAcquisitions:()=>apiFetch<AcquisitionSearch[]>("/api/str/acquisitions",{method:"GET"}),
  saveStrAcquisition:(body:AcquisitionSearchInput)=>apiFetch<AcquisitionSearch>("/api/str/acquisitions",{method:"POST",body:JSON.stringify(body)}),
  updateStrAcquisition:(id:string,body:AcquisitionSearchInput)=>apiFetch<AcquisitionSearch>(`/api/str/acquisitions/${id}`,{method:"PUT",body:JSON.stringify(body)}),
  deleteStrAcquisition:(id:string)=>apiFetch<void>(`/api/str/acquisitions/${id}`,{method:"DELETE"}),
  scanStrAcquisition:(id:string)=>apiFetch<AcquisitionRun>(`/api/str/acquisitions/${id}/scan`,{method:"POST"}),
  strAcquisitionRuns:(id:string)=>apiFetch<AcquisitionRun[]>(`/api/str/acquisitions/${id}/runs`,{method:"GET"}),
  underwriteStr:(deal:StrDeal)=>apiFetch<StrResults>("/api/str/underwrite",{method:"POST",body:JSON.stringify(deal)}),
  strScenarios:()=>apiFetch<StrScenario[]>("/api/str/scenarios",{method:"GET"}),
  saveStrScenario:(body:{name:string;deal:StrDeal})=>apiFetch<StrScenario>("/api/str/scenarios",{method:"POST",body:JSON.stringify(body)}),
  updateStrScenario:(id:string,body:{name:string;deal:StrDeal})=>apiFetch<StrScenario>(`/api/str/scenarios/${id}`,{method:"PUT",body:JSON.stringify(body)}),
  deleteStrScenario:(id:string)=>apiFetch<void>(`/api/str/scenarios/${id}`,{method:"DELETE"}),
  authConfig: () => apiFetch<{ legacy_login_enabled: boolean; platform_context: boolean; portal_url: string | null }>("/api/auth/config", { method: "GET" }),
  me: () => apiFetch<{ user: User; sign_in?: "legacy" | "platform"; workspace_id?: string | null }>("/api/auth/me", { method: "GET" }),
  login: (body: { email: string; password: string }) =>
    apiFetch<{ user: User }>("/api/auth/login", { method: "POST", body: JSON.stringify(body) }),
  register: (body: { name: string; email: string; password: string }) =>
    apiFetch<{ user: User }>("/api/auth/register", { method: "POST", body: JSON.stringify(body) }),
  logout: () => apiFetch<void>("/api/auth/logout", { method: "POST" }),
  profile: () => apiFetch<FinancialProfile>("/api/profile", { method: "GET" }),
  profileProvenance: () => apiFetch<{
    saved: boolean;
    unconfirmed: string[];
    fields: Record<string, { source: "example" | "missing" | "synced" | "manual" | "override"; at: string | null; upstream_as_of: string | null }>;
  }>("/api/profile/provenance", { method: "GET" }),
  saveProfile: (body: FinancialProfile, confirm = false) =>
    apiFetch<FinancialProfile>(confirm ? "/api/profile?confirm_inputs=true" : "/api/profile", { method: "PUT", body: JSON.stringify(body) }),
  smartVaultStatus: () => apiFetch<SmartVaultStatus>("/api/profile/smart-vault-status", { method: "GET" }),
  syncSmartVault: (body: SmartVaultSyncRequest = {}) =>
    apiFetch<SmartVaultSyncResponse>("/api/profile/sync-smart-vault", { method: "POST", body: JSON.stringify(body) }),
  affordability: () => apiFetch<AffordabilityResponse>("/api/affordability", { method: "GET" }),
  providerStatus: () => apiFetch<ProviderStatus>("/api/property-provider", { method: "GET" }),
  searches: () => apiFetch<SavedSearch[]>("/api/searches", { method: "GET" }),
  createSearch: (body: Omit<SavedSearch, "id" | "created_at" | "updated_at" | "last_scanned_at">) =>
    apiFetch<SavedSearch>("/api/searches", { method: "POST", body: JSON.stringify(body) }),
  deleteSearch: (id: string) => apiFetch<void>(`/api/searches/${id}`, { method: "DELETE" }),
  scanSearch: (id: string) => apiFetch<ScanResponse>(`/api/searches/${id}/scan`, { method: "POST" }),
  savedMatches: (id: string) => apiFetch<PropertyMatch[]>(`/api/searches/${id}/matches`, { method: "GET" }),
  simulations: () => apiFetch<SavedSimulation[]>("/api/simulations", { method: "GET" }),
  saveSimulation: (body: { name: string; inputs: Record<string, number> }) =>
    apiFetch<SavedSimulation>("/api/simulations", { method: "POST", body: JSON.stringify(body) }),
  deleteSimulation: (id: string) => apiFetch<void>(`/api/simulations/${id}`, { method: "DELETE" }),
  macro: () => apiFetch<MacroResponse>("/api/macro", { method: "GET" }),
  scenarioA: (body: ScenarioARequest) =>
    apiFetch<ScenarioAResponse>("/api/scenario-a", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  scenarioB: (body: ScenarioBRequest) =>
    apiFetch<ScenarioBResponse>("/api/scenario-b", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  risk: (body: RiskRequest) =>
    apiFetch<RiskResponse>("/api/risk", { method: "POST", body: JSON.stringify(body) }),
};
