"use client";

/** React Query hooks — the ONLY way components read backend state. */

import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import * as strategies from "./strategies";
import * as leads from "./leads";
import * as campaigns from "./campaigns";
import * as integrations from "./integrations";
import * as outreach from "./outreach";
import type { LeadStatus } from "./types";

export function useStrategy(id: string, enabled = true) {
  return useQuery({
    queryKey: ["strategy", id],
    queryFn: () => strategies.getStrategy(id),
    // Turned off once the strategy is deleted, so the polling below does not
    // fetch a 404 in the moment before the page navigates away.
    enabled: enabled && !!id,
    // live pipeline progress: poll while researching/verifying
    refetchInterval: (query) =>
      query.state.data &&
      ["researching", "verifying", "pending"].includes(query.state.data.status)
        ? 4000
        : false,
  });
}

export function useStrategies() {
  return useQuery({
    queryKey: ["strategies"],
    queryFn: strategies.listStrategies,
  });
}

export function useDeleteStrategy() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, password }: { id: string; password: string }) =>
      strategies.deleteStrategy(id, password),
    onSuccess: (_result, { id }) => {
      queryClient.removeQueries({ queryKey: ["strategy-document", id] });
      queryClient.removeQueries({ queryKey: ["analytics", id] });
      return queryClient.invalidateQueries({ queryKey: ["strategies"] });
    },
  });
}

export function useStrategyDocument(id: string, enabled: boolean) {
  return useQuery({
    queryKey: ["strategy-document", id],
    queryFn: () => strategies.getStrategyDocument(id),
    enabled,
  });
}

export function useAnalytics(id: string, granularity: string) {
  return useQuery({
    queryKey: ["analytics", id, granularity],
    queryFn: () => strategies.getAnalytics(id, granularity),
    enabled: !!id,
  });
}

export function useLeads(strategyId: string) {
  return useQuery({
    queryKey: ["leads", strategyId],
    queryFn: () => leads.listLeads(strategyId),
    enabled: !!strategyId,
  });
}

export function useUpdateLeadStatus(strategyId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, status }: { id: string; status: LeadStatus }) =>
      leads.updateLeadStatus(id, status),
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: ["leads", strategyId] }),
  });
}

export function useCampaign(strategyId: string) {
  return useQuery({
    queryKey: ["campaign", strategyId],
    queryFn: () => campaigns.getCampaign(strategyId),
    enabled: !!strategyId,
    refetchInterval: 15000,
  });
}

export function useSequences(strategyId: string) {
  return useQuery({
    queryKey: ["sequences", strategyId],
    queryFn: () => campaigns.listSequences(strategyId),
    enabled: !!strategyId,
  });
}

/** Permanently delete one sequence (GAP-LV-06). Refetches the strategy's
 *  sequence list so the removed cadence disappears without a page reload. */
export function useDeleteSequence(strategyId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (sequenceId: string) => outreach.deleteSequence(sequenceId),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: ["sequences", strategyId] }),
  });
}

/** Activate a DRAFT/PENDING_APPROVAL sequence, or enroll more leads into one
 *  already running (sequence-management-ui). Refetches the sequence list so
 *  the new status and enrollment count show without a reload. */
export function useEnrollSequence(strategyId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ sequenceId, confirmedVersion, leadIds, campaignDurationDays }: {
      sequenceId: string; confirmedVersion: string; leadIds?: string[];
      campaignDurationDays?: number;
    }) => outreach.enrollSequence(sequenceId, confirmedVersion,
      { leadIds, campaignDurationDays }),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: ["sequences", strategyId] }),
  });
}

export function useTemplates() {
  return useQuery({
    queryKey: ["wa-templates"],
    queryFn: campaigns.listTemplates,
  });
}

export function useIntegrations() {
  return useQuery({
    queryKey: ["integrations"],
    queryFn: integrations.getIntegrations,
  });
}

export function useSuppression() {
  return useQuery({
    queryKey: ["suppression"],
    queryFn: integrations.listSuppression,
  });
}
