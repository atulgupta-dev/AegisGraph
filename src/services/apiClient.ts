/**
 * FraudGraph AI — Enterprise API Client
 * Seamlessly interfaces with the FastAPI intelligence service (/api/v1)
 * with graceful fallback to local analytics when running in decoupled mode.
 */

export interface BackendHealth {
  status: string;
  service: string;
  version: string;
  subsystems: {
    graph_engine: string;
    detection_ml: string;
    multi_agent_supervisor: string;
    cryptographic_vault: string;
  };
}

export interface SubgraphResponse {
  center_entity_id: string;
  nodes: Array<{
    id: string;
    label: string;
    entity_type: string;
    risk_score: number;
    risk_level: string;
    properties: Record<string, any>;
  }>;
  edges: Array<{
    id: string;
    source: string;
    target: string;
    amount: number;
    currency: string;
    timestamp: string;
    channel: string;
    is_flagged: boolean;
  }>;
  total_volume: number;
  node_count: number;
  edge_count: number;
}

export interface CycleResponse {
  detected_cycles: string[][];
  cycle_count: number;
  execution_time_ms: number;
  typology: string;
}

export interface RiskScoreResponse {
  entity_id: string;
  raw_model_score: number;
  calibrated_risk_score: number;
  uncertainty_brier: number;
  risk_level: string;
  primary_typology: string;
  feature_drivers: Array<{
    feature_name: string;
    impact_score: number;
    direction: string;
  }>;
  risk_signals: Array<{
    id: string;
    description: string;
    severity: string;
    weight: number;
    evidence_ref: string;
  }>;
}

export interface ApiAlertItem {
  id: string;
  title: string;
  description: string;
  timestamp: string;
  risk_level: string;
  risk_score: number;
  status: string;
  target_account: string;
  amount: string;
  typology: string;
  rule_or_model: string;
}

export interface EscalateAlertResponse {
  alert_id: string;
  case_id: string;
  status: string;
  lead_analyst: string;
  sha256_audit_hash: string;
  message: string;
}

export interface ApiTransactionItem {
  id: string;
  source_account: string;
  target_account: string;
  amount: number;
  currency: string;
  timestamp: string;
  channel: string;
  is_flagged: boolean;
  pattern_type: string;
  risk_score: number;
}

export interface ApiRuleDefinition {
  id: string;
  name: string;
  typology: string;
  description: string;
  severity: string;
  parameters: Record<string, any>;
  is_active: boolean;
  created_by: string;
  last_tuned: string;
}

export interface RuleSimulationResult {
  rule_id: string;
  rule_name: string;
  dataset: string;
  simulated_entities_count: number;
  rule_hits_count: number;
  hit_rate_percentage: number;
  total_exposure_volume_try: number;
  estimated_false_positive_rate: number;
  execution_time_ms: number;
  sample_flagged_entities: string[];
}

export interface ApiComplianceReview {
  case_id: string;
  status: string;
  disposition: string;
  lead_analyst: string;
  compliance_officer?: string | null;
  primary_signature_sha256: string;
  secondary_signature_sha256?: string | null;
  dual_authorized_at?: string | null;
  sar_filing_unlocked: boolean;
  message: string;
}

export interface ApiAuditLog {
  id: string;
  timestamp: string;
  actor: string;
  action: string;
  target_id: string;
  details: string;
  sha256_hash: string;
}

export interface StreamTransactionEvent {
  event_id: string;
  source_account: string;
  target_account: string;
  amount: number;
  currency?: string;
  channel?: string;
  timestamp?: string;
  metadata?: Record<string, any>;
}

export interface StreamIngestResponse {
  batch_id: string;
  events_ingested: number;
  nodes_added_or_updated: number;
  edges_added: number;
  alerts_generated_count: number;
  latency_ms: number;
  throughput_tx_sec: number;
  status: string;
}

export interface StreamMetricsResponse {
  status: string;
  total_events_processed: number;
  current_throughput_tx_sec: number;
  buffer_depth: number;
  max_buffer_capacity: number;
  average_ingest_latency_ms: number;
  alerts_emitted_total: number;
  memory_footprint_mb: number;
  connected_consumers_count: number;
}

export interface StreamSimulateBurstResponse {
  simulation_id: string;
  burst_size: number;
  ingest_duration_seconds: number;
  throughput_tx_sec: number;
  alerts_triggered: number;
  critical_cycles_detected: number;
  status: string;
}

function resolveDefaultApiBaseUrl(): string {
  try {
    const envUrl = (import.meta as any)?.env?.VITE_API_BASE_URL;
    if (typeof envUrl === 'string' && envUrl.trim().length > 0) {
      return envUrl.trim().replace(/\/$/, '');
    }
  } catch {
    // Node/test environments without Vite import.meta.env
  }
  return '/api/v1';
}

class FraudGraphApiClient {
  private baseUrl: string;

  constructor(baseUrl: string = resolveDefaultApiBaseUrl()) {
    this.baseUrl = baseUrl;
  }

  async checkHealth(): Promise<BackendHealth | null> {
    try {
      const rootUrl = this.baseUrl.replace(/\/api\/v1\/?$/, '');
      const res = await fetch(`${rootUrl}/health`);
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async getSubgraph(entityId: string, dataset: string = 'ibm_amlsim_500k', maxHops: number = 2, minAmount: number = 0): Promise<SubgraphResponse | null> {
    try {
      const res = await fetch(`${this.baseUrl}/graphs/subgraph`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ entity_id: entityId, dataset, max_hops: maxHops, min_amount: minAmount }),
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async detectCycles(dataset: string = 'ibm_amlsim_500k', minAmount: number = 0, maxCycleLength: number = 6): Promise<CycleResponse | null> {
    try {
      const res = await fetch(`${this.baseUrl}/graphs/algorithms/cycles`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dataset, min_amount: minAmount, max_cycle_length: maxCycleLength }),
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async getRiskScore(entityId: string, dataset: string = 'ibm_amlsim_500k', lookbackDays: number = 30): Promise<RiskScoreResponse | null> {
    try {
      const res = await fetch(`${this.baseUrl}/risk/score`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ entity_id: entityId, dataset, lookback_days: lookbackDays }),
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async depositEvidence(caseId: string, title: string, evidenceType: string, rawContent: string): Promise<any | null> {
    try {
      const res = await fetch(`${this.baseUrl}/evidence/deposit`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ case_id: caseId, title, evidence_type: evidenceType, raw_content: rawContent }),
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async explainSubgraph(entityId: string = 'TR-90421073', dataset: string = 'ibm_amlsim_500k'): Promise<any | null> {
    try {
      const res = await fetch(`${this.baseUrl}/graphs/explain?entity_id=${encodeURIComponent(entityId)}&dataset=${encodeURIComponent(dataset)}`, {
        method: 'POST',
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async fetchSarXml(caseId: string): Promise<string | null> {
    try {
      const res = await fetch(`${this.baseUrl}/evidence/${caseId}/sar-xml`);
      if (!res.ok) return null;
      return await res.text();
    } catch {
      return null;
    }
  }

  getInvestigationStreamUrl(caseId: string, entityId: string = 'ACC-849201', dataset: string = 'ibm_amlsim_500k'): string {
    return `${this.baseUrl}/investigations/stream/${encodeURIComponent(caseId)}?entity_id=${encodeURIComponent(entityId)}&dataset=${encodeURIComponent(dataset)}`;
  }

  async verifyHash(sha256Hash: string): Promise<any | null> {
    try {
      const res = await fetch(`${this.baseUrl}/evidence/verify`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sha256_hash: sha256Hash }),
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async getAlerts(severity?: string, status?: string, search?: string): Promise<ApiAlertItem[]> {
    try {
      const params = new URLSearchParams();
      if (severity && severity !== 'all') params.append('severity', severity);
      if (status && status !== 'all') params.append('status', status);
      if (search) params.append('search', search);

      const res = await fetch(`${this.baseUrl}/alerts/?${params.toString()}`);
      if (!res.ok) return [];
      return await res.json();
    } catch {
      return [];
    }
  }

  async escalateAlert(alertId: string, targetAccount: string, analystNotes?: string): Promise<EscalateAlertResponse | null> {
    try {
      const res = await fetch(`${this.baseUrl}/alerts/escalate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          alert_id: alertId,
          target_account: targetAccount,
          analyst_notes: analystNotes || 'Escalated for immediate multi-agent critical review',
        }),
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async getTransactions(patternType?: string, minAmount?: number, search?: string): Promise<ApiTransactionItem[]> {
    try {
      const params = new URLSearchParams();
      if (patternType && patternType !== 'all') params.append('pattern_type', patternType);
      if (minAmount !== undefined && minAmount > 0) params.append('min_amount', minAmount.toString());
      if (search) params.append('search', search);

      const res = await fetch(`${this.baseUrl}/transactions/?${params.toString()}`);
      if (!res.ok) return [];
      return await res.json();
    } catch {
      return [];
    }
  }

  async getRules(typology?: string, isActive?: boolean): Promise<ApiRuleDefinition[]> {
    try {
      const params = new URLSearchParams();
      if (typology && typology !== 'all') params.append('typology', typology);
      if (isActive !== undefined) params.append('is_active', isActive.toString());

      const res = await fetch(`${this.baseUrl}/rules/?${params.toString()}`);
      if (!res.ok) return [];
      return await res.json();
    } catch {
      return [];
    }
  }

  async createRule(payload: { name: string; typology: string; description: string; severity?: string; parameters: Record<string, any>; is_active?: boolean }): Promise<ApiRuleDefinition | null> {
    try {
      const res = await fetch(`${this.baseUrl}/rules/`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async toggleRule(ruleId: string): Promise<ApiRuleDefinition | null> {
    try {
      const res = await fetch(`${this.baseUrl}/rules/${encodeURIComponent(ruleId)}/toggle`, {
        method: 'PATCH',
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async simulateRule(ruleId: string, dataset: string = 'ibm_amlsim_500k', sampleLimit: number = 100): Promise<RuleSimulationResult | null> {
    try {
      const res = await fetch(`${this.baseUrl}/rules/${encodeURIComponent(ruleId)}/simulate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dataset, sample_entities_limit: sampleLimit }),
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async submitCaseReview(caseId: string, disposition: string, justification: string, leadAnalyst: string = 'Analyst E. Kaya'): Promise<ApiComplianceReview | null> {
    try {
      const res = await fetch(`${this.baseUrl}/compliance/reviews/submit`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          case_id: caseId,
          disposition,
          justification,
          lead_analyst: leadAnalyst,
        }),
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async approveCaseReview(caseId: string, complianceOfficer: string = 'MLRO S. Demir', notes?: string): Promise<ApiComplianceReview | null> {
    try {
      const res = await fetch(`${this.baseUrl}/compliance/reviews/${encodeURIComponent(caseId)}/approve`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          compliance_officer: complianceOfficer,
          notes: notes || 'Compliance authorization granted after independent verification.',
        }),
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async remandCaseReview(caseId: string, complianceOfficer: string = 'MLRO S. Demir', remandReasons: string = 'Insufficient evidence'): Promise<ApiComplianceReview | null> {
    try {
      const res = await fetch(`${this.baseUrl}/compliance/reviews/${encodeURIComponent(caseId)}/remand`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          compliance_officer: complianceOfficer,
          remand_reasons: remandReasons,
        }),
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async getAuditLogs(limit: number = 50, search?: string): Promise<ApiAuditLog[]> {
    try {
      const params = new URLSearchParams({ limit: limit.toString() });
      if (search) params.append('search', search);

      const res = await fetch(`${this.baseUrl}/compliance/audit-logs?${params.toString()}`);
      if (!res.ok) return [];
      return await res.json();
    } catch {
      return [];
    }
  }

  async getStreamMetrics(): Promise<StreamMetricsResponse | null> {
    try {
      const res = await fetch(`${this.baseUrl}/stream/metrics`);
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async ingestTransactionStream(
    events: StreamTransactionEvent[],
    datasetTarget: string = 'ibm_amlsim_500k',
    evaluateRules: boolean = true
  ): Promise<StreamIngestResponse | null> {
    try {
      const res = await fetch(`${this.baseUrl}/stream/ingest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          events,
          dataset_target: datasetTarget,
          evaluate_rules: evaluateRules,
        }),
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }

  async simulateStreamBurst(
    burstSize: number = 1000,
    injectCircularLoop: boolean = true,
    datasetTarget: string = 'ibm_amlsim_500k'
  ): Promise<StreamSimulateBurstResponse | null> {
    try {
      const res = await fetch(`${this.baseUrl}/stream/simulate-burst`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          burst_size: burstSize,
          inject_circular_loop: injectCircularLoop,
          dataset_target: datasetTarget,
        }),
      });
      if (!res.ok) return null;
      return await res.json();
    } catch {
      return null;
    }
  }
}

export const apiClient = new FraudGraphApiClient();
