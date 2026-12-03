
import {  useCallback, useEffect, useState } from 'react'
import { getTasks, getHealth } from './services/api'
import PipelineRunner from './features/pipeline/PipelineRunner'
import VariationsTable from './features/variations/VariationsTable'
import TaskInspector from './features/task-inspector/TaskInspector'
import type { TaskSummary } from './types/api'
import logo from './assets/logo.svg'

type ActivePage = 'pipeline' | 'variations' | 'inspector'

const navigation = [
  {
    id: 'pipeline' as ActivePage,
    label: 'Generate',
    description: 'Create verified coding tasks',
  },
  {
    id: 'variations' as ActivePage,
    label: 'Tasks',
    description: 'Explore generated tasks',
  },
  {
    id: 'inspector' as ActivePage,
    label: 'Details',
    description: 'Inspect task files and results',
  },
]

const isMockMode = import.meta.env.VITE_USE_MOCKS === '1'

function App() {
  const [activePage, setActivePage] = useState<ActivePage>('pipeline')
  const [selectedTask, setSelectedTask] = useState<TaskSummary | null>(null)
  const [tasks, setTasks] = useState<TaskSummary[]>([])
  const [tasksLoading, setTasksLoading] = useState(true)
  const [tasksError, setTasksError] = useState<string | null>(null)
  const [backendHealthy, setBackendHealthy] = useState<boolean | null>(null)

  const loadTasks = useCallback(async () => {
    setTasksLoading(true)
    setTasksError(null)

    try {
      const data = await getTasks()
      setTasks(data)

      setSelectedTask((currentTask) => {
        if (currentTask) {
          return currentTask
        }

        return data.find((item) => item.status === 'harbor_passed') ?? null
      })
    } catch (error) {
      setTasksError(
        error instanceof Error
          ? error.message
          : 'Unable to load tasks.',
      )
    } finally {
      setTasksLoading(false)
    }
  }, [])

  useEffect(() => {
    let isActive = true

    getTasks()
      .then((data) => {
        if (isActive) {
          setTasks(data)

          setSelectedTask((currentTask) => {
            if (currentTask) return currentTask

            return (
              data.find((task) => task.status === 'harbor_passed') ?? null
            )
          })
        }
      })
      .catch((error: unknown) => {
        if (isActive) {
          setTasksError(
            error instanceof Error
              ? error.message
              : 'Unable to load tasks.',
          )
        }
      })
      .finally(() => {
        if (isActive) setTasksLoading(false)
      })

    return () => {
      isActive = false
    }
  }, [])

useEffect(() => {
  if (isMockMode) {
    return
  }

  let isActive = true

  getHealth()
    .then(() => {
      if (isActive) {
        setBackendHealthy(true)
      }
    })
    .catch(() => {
      if (isActive) {
        setBackendHealthy(false)
      }
    })

  return () => {
    isActive = false
  }
}, [])

  const currentPage = navigation.find(
    (item) => item.id === activePage,
  )!

  const handleSelectTask = (task: TaskSummary) => {
    setSelectedTask(task)
    setActivePage('inspector')
  }

  const renderPage = () => {
    switch (activePage) {
      case 'pipeline':
        return <PipelineRunner onRunComplete={loadTasks} />

      case 'variations':
        return (
          <VariationsTable
            tasks={tasks}
            isLoading={tasksLoading}
            error={tasksError}
            onRefresh={loadTasks}
            onSelectTask={handleSelectTask}
          />
        )

      case 'inspector':
      return (
        <TaskInspector
          task={selectedTask}
          tasks={tasks}
          isLoading={tasksLoading}
          error={tasksError}
          onRefresh={loadTasks}
          onSelectTask={handleSelectTask}
        />
      )
    }
  }

  return (
    <div className="min-h-screen bg-bg text-text">
      <div className="flex min-h-screen">
        {/* Sidebar */}
        <aside className="hidden w-[240px] shrink-0 flex-col border-r border-border bg-surface lg:flex">
          <div className="border-b border-border px-5 py-5">
            <div className="flex items-center gap-3">
              <img
                src={logo}
                alt="Task Factory"
                className="h-10 w-10"
              />
              <div>
                <h1 className="text-base font-bold tracking-tight text-text">
                  Task Factory
                </h1>
                <p className="mt-0.5 text-xs text-text-muted">
                  by Team Innodata · Track 1
                </p>
              </div>
            </div>
          </div>

          <nav className="flex-1 px-3 py-6">
            <p className="mb-3 px-3 text-xs font-semibold text-text-muted">
              Workspace
            </p>

            <div className="space-y-1">
              {navigation.map((item, index) => {
                const isActive = activePage === item.id

                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setActivePage(item.id)}
                    aria-current={isActive ? 'page' : undefined}
                    className={`flex w-full items-center gap-3 rounded-xl px-3 py-3 text-left transition-colors ${
                      isActive
                        ? 'bg-brand-soft text-brand'
                        : 'text-text-muted hover:bg-surface-muted hover:text-text'
                    }`}
                  >
                    <span
                      className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-sm font-semibold ${
                        isActive
                          ? 'bg-brand text-white'
                          : 'bg-surface-muted text-text-muted'
                      }`}
                    >
                      {String(index + 1).padStart(2, '0')}
                    </span>

                    <span className="min-w-0 flex-1">
                      <span className="block text-sm font-semibold">
                        {item.label}
                      </span>
                      <span className="mt-1 block text-xs text-text-muted">
                        {item.description}
                      </span>
                    </span>
                  </button>
                )
              })}
            </div>
          </nav>

          <div className="border-t border-border p-4">
            <div className="rounded-xl border border-border bg-surface-muted p-4">
              <p className="text-sm font-semibold text-text">
                Target repository
              </p>
              <p className="mt-2 text-sm text-text-muted">
                pallets/click
              </p>
              <p className="mt-1 font-mono text-xs text-text-muted">
                Version 8.5.1
              </p>
              <p className="mt-2 font-mono text-xs text-text-muted">
                cf19179
              </p>
            </div>
          </div>
        </aside>

        {/* Main content */}
        <main className="flex min-w-0 flex-1 flex-col">
          {/* Header */}
          <header className="sticky top-0 z-20 flex min-h-16 items-center justify-between border-b border-border bg-surface px-5 sm:px-8">
            <div className="flex min-w-0 items-center gap-3">
              <img
                src={logo}
                alt=""
                className="h-8 w-8 lg:hidden"
              />
              <div className="min-w-0">
                <p className="truncate text-xs text-text-muted">
                  Task Factory
                  <span className="mx-2">/</span>
                  <span className="font-medium text-text">
                    {currentPage.label}
                  </span>
                </p>
                <p className="hidden text-xs text-text-muted sm:block">
                  Verified coding tasks, generated from real code.
                </p>
              </div>
            </div>

            <div className="flex items-center gap-3 text-xs text-text-muted">
              <span className="flex items-center gap-2 rounded-full border border-border px-3 py-1.5">
                <span
                  className={`h-2 w-2 rounded-full ${
                    backendHealthy === true
                      ? 'bg-green-500'
                      : backendHealthy === false
                        ? 'bg-red-500'
                        : 'bg-yellow-500'
                  }`}
                />
                {isMockMode
                  ? 'Mock Mode'
                  : backendHealthy === true
                    ? 'Backend Connected'
                    : backendHealthy === false
                      ? 'Backend Unavailable'
                      : 'Checking backend...'}
              </span>

              <span className="hidden rounded-full border border-border px-3 py-1.5 sm:inline-flex">
                pallets/click
              </span>
            </div>
          </header>

          {/* Mobile navigation */}
          <nav
            aria-label="Main navigation"
            className="flex gap-2 overflow-x-auto border-b border-border bg-surface px-4 py-3 lg:hidden"
          >
            {navigation.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setActivePage(item.id)}
                aria-current={activePage === item.id ? 'page' : undefined}
                className={`shrink-0 rounded-lg px-4 py-2 text-sm font-medium transition-colors ${
                  activePage === item.id
                    ? 'bg-brand text-white'
                    : 'bg-surface-muted text-text-muted hover:text-text'
                }`}
              >
                {item.label}
              </button>
            ))}
          </nav>

          {/* Page content */}
          <div className="mx-auto w-full max-w-[1280px] flex-1 px-4 py-6 sm:px-8 sm:py-8">
            <div className="mb-7">
              <h2 className="text-2xl font-bold tracking-tight text-text">
                {currentPage.label}
              </h2>
              <p className="mt-2 text-sm text-text-muted">
                {currentPage.description}
              </p>
            </div>

            {renderPage()}

            <footer className="mt-12 border-t border-border py-5">
              <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-text-muted">
                <p>
                  Task Factory · pallets/click · Harbor 0.25.0
                </p>
                <div className="flex items-center gap-4">
                  <a
                    href="https://github.com/Abhishekkumar071/innodata-coding-task-factory"
                    target="_blank"
                    rel="noreferrer"
                    className="hover:text-brand"
                  >
                    GitHub
                  </a>
                  <a
                    href="https://github.com/Abhishekkumar071/innodata-coding-task-factory/blob/dev/docs/UI_DESIGN_BRIEF.md"
                    target="_blank"
                    rel="noreferrer"
                    className="hover:text-brand"
                  >
                    Documentation
                  </a>
                </div>
              </div>
            </footer>
          </div>
        </main>
      </div>
    </div>
  )
}

export default App
