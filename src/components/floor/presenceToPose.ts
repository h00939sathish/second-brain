import type { AgentPresence } from '../../types';

export type Pose = 'typing' | 'reading' | 'waiting' | 'idle' | 'stale';
export type Region = 'desk' | 'lounge';

export interface PoseDescriptor {
  pose: Pose;
  animationClass: string;
  region: Region;
  badge: string;
  ariaLabel: string;
  static: boolean;
}

export function presenceToPose(p: AgentPresence): PoseDescriptor {
  let pose: Pose;
  let animationClass: string;
  let region: Region;
  let badge: string;
  let isStatic = false;

  switch (p.status) {
    case 'running':
      pose = 'typing';
      animationClass = 'pixel-anim-typing';
      region = 'desk';
      badge = 'RUNNING';
      break;
    case 'review':
      pose = 'reading';
      animationClass = 'pixel-anim-reading';
      region = 'desk';
      badge = 'REVIEW';
      break;
    case 'blocked':
      pose = 'waiting';
      animationClass = 'pixel-anim-waiting';
      region = 'desk';
      badge = 'BLOCKED';
      break;
    case 'idle':
      pose = 'idle';
      animationClass = 'pixel-anim-idle';
      region = 'lounge';
      badge = 'IDLE';
      break;
    case 'stale':
      pose = 'stale';
      animationClass = 'pixel-static';
      region = 'desk';
      badge = 'STALE';
      isStatic = true;
      break;
    default:
      pose = 'idle';
      animationClass = 'pixel-anim-idle';
      region = 'lounge';
      badge = 'IDLE';
      break;
  }

  const taskPart = p.currentTask?.title ? `, task: ${p.currentTask.title}` : '';
  const ariaLabel = `${p.name} (${p.code}), ${p.status}${taskPart}`;

  return {
    pose,
    animationClass,
    region,
    badge,
    ariaLabel,
    static: isStatic,
  };
}
