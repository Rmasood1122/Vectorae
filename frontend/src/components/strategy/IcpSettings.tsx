"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { getIcp, updateIcp, type IcpCriteria } from "@/lib/api/strategies";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";

const INDUSTRIES = [
  "HVAC", "Plumbing", "Electrical", "Fire Protection", "Roofing",
  "General Contracting", "Drywall", "Painting", "Flooring", "Carpentry"
];

const COMPANY_SIZES = [
  "1-10", "11-50", "51-200", "201-500", "501-1000", "1000+"
];

const LOCATIONS = [
  // US States
  "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado",
  "Connecticut", "Delaware", "Florida", "Georgia", "Hawaii", "Idaho",
  "Illinois", "Indiana", "Iowa", "Kansas", "Kentucky", "Louisiana",
  "Maine", "Maryland", "Massachusetts", "Michigan", "Minnesota", "Mississippi",
  "Missouri", "Montana", "Nebraska", "Nevada", "New Hampshire", "New Jersey",
  "New Mexico", "New York", "North Carolina", "North Dakota", "Ohio", "Oklahoma",
  "Oregon", "Pennsylvania", "Rhode Island", "South Carolina", "South Dakota",
  "Tennessee", "Texas", "Utah", "Vermont", "Virginia", "Washington",
  "West Virginia", "Wisconsin", "Wyoming",
  // Countries
  "Canada", "United Kingdom", "Australia", "Germany", "France"
];

interface IcpSettingsProps {
  strategyId: string;
}

/** Multi-select component for ICP criteria configuration.
 *  Shows current criteria with edit mode toggle. */
export function IcpSettings({ strategyId }: IcpSettingsProps) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [localCriteria, setLocalCriteria] = useState<IcpCriteria>({});

  const { data, isLoading, error } = useQuery({
    queryKey: ["strategy-icp", strategyId],
    queryFn: () => getIcp(strategyId),
    staleTime: 5 * 60 * 1000,
  });

  const updateMutation = useMutation({
    mutationFn: (criteria: IcpCriteria) => updateIcp(strategyId, criteria),
    onSuccess: () => {
      toast.success("Search criteria updated");
      queryClient.invalidateQueries({ queryKey: ["strategy-icp", strategyId] });
      setEditing(false);
    },
    onError: (err: unknown) => {
      const message = err instanceof Error ? err.message : "Failed to update criteria";
      toast.error(message);
    },
  });

  const handleStartEdit = () => {
    if (data?.icp) {
      setLocalCriteria(data.icp);
    }
    setEditing(true);
  };

  const handleSave = () => {
    updateMutation.mutate(localCriteria);
  };

  const handleCancel = () => {
    setEditing(false);
    setLocalCriteria({});
  };

  const toggleItem = (category: keyof IcpCriteria, item: string) => {
    const list = (localCriteria[category] as string[]) || [];
    const updated = list.includes(item)
      ? list.filter(i => i !== item)
      : [...list, item];
    setLocalCriteria({ ...localCriteria, [category]: updated });
  };

  if (error) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="text-sm">Search Criteria</CardTitle>
        </CardHeader>
        <CardContent className="text-sm text-destructive">
          Could not load criteria. Try again.
        </CardContent>
      </Card>
    );
  }

  if (isLoading) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="text-sm">Search Criteria</CardTitle>
        </CardHeader>
        <CardContent className="text-sm text-muted-foreground">
          Loading...
        </CardContent>
      </Card>
    );
  }

  const icp = data?.icp || {};
  const hasIndustries = icp.industries && icp.industries.length > 0;
  const hasLocations = icp.locations && icp.locations.length > 0;

  if (!editing) {
    return (
      <Card>
        <CardHeader className="flex-row items-center justify-between">
          <CardTitle className="text-sm">Search Criteria</CardTitle>
          <Button
            size="sm"
            variant="outline"
            onClick={handleStartEdit}
          >
            Edit
          </Button>
        </CardHeader>
        <CardContent className="space-y-4 text-sm">
          {!hasIndustries && !hasLocations && (
            <p className="text-muted-foreground">
              Set your search criteria to enable pipeline automation
            </p>
          )}
          {hasIndustries && (
            <div>
              <p className="mb-2 font-medium">Industries</p>
              <div className="flex flex-wrap gap-2">
                {icp.industries?.map(ind => (
                  <Badge key={ind} variant="secondary">{ind}</Badge>
                ))}
              </div>
            </div>
          )}
          {icp.keywords && icp.keywords.length > 0 && (
            <div>
              <p className="mb-2 font-medium">Keywords</p>
              <div className="flex flex-wrap gap-2">
                {icp.keywords.map(kw => (
                  <Badge key={kw} variant="secondary">{kw}</Badge>
                ))}
              </div>
            </div>
          )}
          {hasLocations && (
            <div>
              <p className="mb-2 font-medium">Locations</p>
              <div className="flex flex-wrap gap-2">
                {icp.locations?.map(loc => (
                  <Badge key={loc} variant="secondary">{loc}</Badge>
                ))}
              </div>
            </div>
          )}
          {icp.company_size_ranges && icp.company_size_ranges.length > 0 && (
            <div>
              <p className="mb-2 font-medium">Company Sizes</p>
              <div className="flex flex-wrap gap-2">
                {icp.company_size_ranges.map(size => (
                  <Badge key={size} variant="secondary">{size}</Badge>
                ))}
              </div>
            </div>
          )}
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm">Edit Search Criteria</CardTitle>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        <div>
          <p className="mb-2 font-medium">Industries</p>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
            {INDUSTRIES.map(ind => (
              <label key={ind} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={(localCriteria.industries || []).includes(ind)}
                  onChange={() => toggleItem("industries", ind)}
                  className="rounded border border-border"
                />
                <span>{ind}</span>
              </label>
            ))}
          </div>
        </div>

        <div>
          <p className="mb-2 font-medium">Locations</p>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
            {LOCATIONS.map(loc => (
              <label key={loc} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={(localCriteria.locations || []).includes(loc)}
                  onChange={() => toggleItem("locations", loc)}
                  className="rounded border border-border"
                />
                <span>{loc}</span>
              </label>
            ))}
          </div>
        </div>

        <div>
          <p className="mb-2 font-medium">Company Sizes</p>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
            {COMPANY_SIZES.map(size => (
              <label key={size} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={(localCriteria.company_size_ranges || []).includes(size)}
                  onChange={() => toggleItem("company_size_ranges", size)}
                  className="rounded border border-border"
                />
                <span>{size}</span>
              </label>
            ))}
          </div>
        </div>

        <div>
          <p className="mb-2 font-medium">Keywords (optional)</p>
          <textarea
            className="w-full rounded border border-border bg-background px-2 py-1 text-xs"
            rows={2}
            placeholder="Comma-separated keywords to search for"
            value={(localCriteria.keywords || []).join(", ")}
            onChange={(e) => {
              const keywords = e.target.value
                .split(",")
                .map(k => k.trim())
                .filter(k => k.length > 0);
              setLocalCriteria({ ...localCriteria, keywords });
            }}
          />
        </div>

        <div className="flex gap-2">
          <Button
            size="sm"
            onClick={handleSave}
            disabled={updateMutation.isPending}
          >
            {updateMutation.isPending ? "Saving..." : "Save"}
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={handleCancel}
            disabled={updateMutation.isPending}
          >
            Cancel
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
