import type { AgentPresence } from '../../types';
import { presenceToPose, Region } from './presenceToPose';

export interface DeskSlot {
  agentKey: string;
  region: Region;
  index: number;
}

export interface OfficeLayout {
  slots: DeskSlot[];
  overflow: number;
}

export function officeLayout(agents: AgentPresence[], displayLimit: number): OfficeLayout {
  const sorted = [...agents].sort((a, b) => {
    const keyA = `${a.workspace}:${a.id}`;
    const keyB = `${b.workspace}:${b.id}`;
    return keyA.localeCompare(keyB);
  });

  const overflow = Math.max(0, sorted.length - displayLimit);
  const visible = sorted.slice(0, displayLimit);

  const regionCounts: Record<Region, number> = {
    desk: 0,
    lounge: 0,
  };

  const slots: DeskSlot[] = visible.map((agent) => {
    const agentKey = `${agent.workspace}:${agent.id}`;
    const poseDesc = presenceToPose(agent);
    const region = poseDesc.region;
    const index = regionCounts[region]++;

    return {
      agentKey,
      region,
      index,
    };
  });

  return {
    slots,
    overflow,
  };
}
