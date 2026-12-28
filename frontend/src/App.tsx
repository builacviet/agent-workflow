import { useCallback, useEffect, useState } from 'react';
import {
  checkHealth,
  clearStoredAuthCredentials,
  getStoredAuthToken,
  listTasks,
  setOnUnauthorizedHandler,
  setStoredAuthCredentials,
  subscribeTaskEvents,
} from './api/client';
import { AgentsRoutingView } from './components/AgentsRoutingView';
import { AuthModal } from './components/AuthModal';
import { KanbanBoard } from './components/KanbanBoard';
import { NewTaskModal } from './components/NewTaskModal';
import { Sidebar, type NavSection } from './components/Sidebar';
import { TaskDetailView } from './components/TaskDetailView';
import { TelegramSettingsView } from './components/TelegramSettingsView';
import { ToastContainer, type ToastItem } from './components/ToastContainer';
import type { TaskSummary } from './types/api';

export function App() {
  const [activeSection, setActiveSection] = useState<NavSection>('kanban');
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);

  const [tasks, setTasks] = useState<TaskSummary[]>([]);
  const [tasksLoading, setTasksLoading] = useState(true);
  const [tasksError, setTasksError] = useState('');

  const [controllerOnline, setControllerOnline] = useState(false);
  const [sseConnected, setSseConnected] = useState(false);

  const [hasAuth, setHasAuth] = useState(() => Boolean(getStoredAuthToken()));
  const [showAuthModal, setShowAuthModal] = useState(false);
  const [showNewTaskModal, setShowNewTaskModal] = useState(false);

  const [toasts, setToasts] = useState<ToastItem[]>([]);

  useEffect(() => {
    setOnUnauthorizedHandler(() => {
      setShowAuthModal(true);
    });
    return () => setOnUnauthorizedHandler(null);
  }, []);

  const fetchTasks = useCallback(async () => {
    setTasksLoading(true);
    setTasksError('');
    try {
      const items = await listTasks();
      setTasks(items);
    } catch (err) {
      setTasksError((err as Error).message || 'Failed to load tasks.');
    } finally {
      setTasksLoading(false);
    }
  }, []);

  useEffect(() => {
    void fetchTasks();
  }, [fetchTasks]);

  // Poll /healthz for Controller --watch status
  useEffect(() => {
    let active = true;
    const poll = async () => {
      const ok = await checkHealth();
      if (active) setControllerOnline(ok);
    };
    void poll();
    const timer = setInterval(() => void poll(), 15000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);

  // Subscribe to real-time SSE task events for toast notifications + board sync
  useEffect(() => {
    const unsubscribe = subscribeTaskEvents(
      (event) => {
        const toastId = `${event.event_id}-${Date.now()}`;
        setToasts((prev) => [...prev, { id: toastId, event }].slice(-3));
        setTimeout(() => {
          setToasts((prev) => prev.filter((item) => item.id !== toastId));
        }, 5000);
        void fetchTasks();
      },
      setSseConnected,
    );
    return unsubscribe;
  }, [fetchTasks]);

  const handleAuthSubmit = (username: string, password: string) => {
    setStoredAuthCredentials(username, password);
    setHasAuth(true);
    setShowAuthModal(false);
    void fetchTasks();
  };

  const handleSignOut = () => {
    clearStoredAuthCredentials();
    setHasAuth(false);
    setShowAuthModal(true);
  };

  const handleNavigate = (section: NavSection) => {
    setActiveSection(section);
    setSelectedTaskId(null);
  };

  const handleOpenTask = (taskId: string) => {
    setSelectedTaskId(taskId);
    setActiveSection('kanban');
  };

  const defaultRepo = tasks[0]?.repository || 'builacviet/agent-workflow';

  return (
    <div className="flex h-screen w-screen overflow-hidden bg-[#F7F8FA] text-[#111827]">
      <Sidebar
        activeSection={activeSection}
        onNavigate={handleNavigate}
        controllerOnline={controllerOnline}
        sseConnected={sseConnected}
        hasAuth={hasAuth}
        onSignOut={handleSignOut}
        onOpenAuth={() => setShowAuthModal(true)}
      />

      <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
        {selectedTaskId ? (
          <TaskDetailView
            taskId={selectedTaskId}
            onBack={() => setSelectedTaskId(null)}
            onTaskMutated={() => void fetchTasks()}
            onNavigateAgents={() => handleNavigate('agents')}
          />
        ) : activeSection === 'kanban' ? (
          <KanbanBoard
            tasks={tasks}
            loading={tasksLoading}
            error={tasksError}
            onRefresh={() => void fetchTasks()}
            onSelectTask={(id) => setSelectedTaskId(id)}
            onOpenNewTask={() => setShowNewTaskModal(true)}
          />
        ) : activeSection === 'agents' ? (
          <AgentsRoutingView />
        ) : (
          <TelegramSettingsView />
        )}
      </main>

      <NewTaskModal
        isOpen={showNewTaskModal}
        defaultRepository={defaultRepo}
        onClose={() => setShowNewTaskModal(false)}
        onCreated={() => void fetchTasks()}
      />

      <AuthModal
        isOpen={showAuthModal}
        onSubmit={handleAuthSubmit}
        onClose={() => setShowAuthModal(false)}
      />

      <ToastContainer
        toasts={toasts}
        onDismiss={(id) =>
          setToasts((prev) => prev.filter((item) => item.id !== id))
        }
        onOpenTask={handleOpenTask}
      />
    </div>
  );
}
export default App;
