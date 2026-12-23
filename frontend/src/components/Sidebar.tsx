import {
  Activity,
  Bot,
  ExternalLink,
  Kanban,
  LogOut,
  Send,
} from 'lucide-react';

export type NavSection = 'kanban' | 'agents' | 'telegram';

interface SidebarProps {
  activeSection: NavSection;
  onNavigate: (section: NavSection) => void;
  controllerOnline: boolean;
  sseConnected: boolean;
  hasAuth: boolean;
  onSignOut: () => void;
  onOpenAuth: () => void;
}

const OBSERVABILITY_URL =
  import.meta.env.VITE_OBSERVABILITY_URL || 'http://localhost:3000';

export function Sidebar({
  activeSection,
  onNavigate,
  controllerOnline,
  sseConnected,
  hasAuth,
  onSignOut,
  onOpenAuth,
}: SidebarProps) {
  const navItems: Array<{
    id: NavSection;
    label: string;
    icon: typeof Kanban;
  }> = [
    { id: 'kanban', label: 'Kanban Board', icon: Kanban },
    { id: 'agents', label: 'Agents & Routing', icon: Bot },
    { id: 'telegram', label: 'Telegram Settings', icon: Send },
  ];

  return (
    <aside className="flex h-screen w-60 shrink-0 flex-col border-r border-[#E5E7EB] bg-[#FFFFFF]">
      <div className="flex h-14 items-center gap-2.5 border-b border-[#E5E7EB] px-4">
        <div className="flex h-7 w-7 items-center justify-center rounded-md bg-[#111827] text-xs font-semibold text-white">
          AW
        </div>
        <div className="min-w-0">
          <div className="truncate text-sm font-semibold text-[#111827]">
            Agent Workflow
          </div>
          <div className="text-[11px] text-[#6B7280]">Admin Console</div>
        </div>
      </div>

      <nav className="flex-1 space-y-1 p-3">
        <div className="px-2 pb-1 text-[11px] font-medium uppercase tracking-wider text-[#6B7280]">
          Workspace
        </div>
        {navItems.map((item) => {
          const Icon = item.icon;
          const isActive = activeSection === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onNavigate(item.id)}
              className={`flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-left text-sm transition-colors ${
                isActive
                  ? 'bg-[#F7F8FA] font-medium text-[#111827] ring-1 ring-inset ring-[#E5E7EB]'
                  : 'text-[#6B7280] hover:bg-[#F7F8FA] hover:text-[#111827]'
              }`}
            >
              <Icon className="h-4 w-4 shrink-0" />
              <span>{item.label}</span>
            </button>
          );
        })}

        <div className="pt-4">
          <div className="px-2 pb-1 text-[11px] font-medium uppercase tracking-wider text-[#6B7280]">
            Telemetry
          </div>
          <a
            href={OBSERVABILITY_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="flex w-full items-center justify-between rounded-md px-2.5 py-2 text-sm text-[#6B7280] transition-colors hover:bg-[#F7F8FA] hover:text-[#111827]"
          >
            <span className="flex items-center gap-2.5">
              <Activity className="h-4 w-4 shrink-0" />
              <span>Observability</span>
            </span>
            <ExternalLink className="h-3.5 w-3.5 text-[#6B7280]" />
          </a>
        </div>
      </nav>

      <div className="space-y-2 border-t border-[#E5E7EB] p-3">
        <div className="rounded-md border border-[#E5E7EB] bg-[#F7F8FA] px-2.5 py-2">
          <div className="flex items-center justify-between text-xs font-medium text-[#111827]">
            <span>Controller --watch</span>
            <span
              className={`inline-flex items-center gap-1.5 text-[11px] ${
                controllerOnline ? 'text-emerald-700' : 'text-red-700'
              }`}
            >
              <span
                className={`h-2 w-2 rounded-full ${
                  controllerOnline ? 'bg-emerald-500' : 'bg-red-500'
                }`}
              />
              {controllerOnline ? 'Online' : 'Offline'}
            </span>
          </div>
          <div className="mt-1 flex items-center justify-between text-[11px] text-[#6B7280]">
            <span>Event Stream (SSE)</span>
            <span>{sseConnected ? 'Live' : 'Reconnecting'}</span>
          </div>
        </div>

        {hasAuth ? (
          <button
            type="button"
            onClick={onSignOut}
            className="flex w-full items-center justify-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-2.5 py-1.5 text-xs font-medium text-[#6B7280] hover:bg-[#F7F8FA] hover:text-[#111827]"
          >
            <LogOut className="h-3.5 w-3.5" />
            <span>Sign out</span>
          </button>
        ) : (
          <button
            type="button"
            onClick={onOpenAuth}
            className="flex w-full items-center justify-center rounded-md border border-[#E5E7EB] bg-white px-2.5 py-1.5 text-xs font-medium text-[#111827] hover:bg-[#F7F8FA]"
          >
            Authenticate
          </button>
        )}
      </div>
    </aside>
  );
}
