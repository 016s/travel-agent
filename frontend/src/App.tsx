import BackendStatus from './BackendStatus'
import Chat from './Chat'

export default function App() {
  return (
    <main className="app">
      <header className="app-header">
        <h1>旅游规划 Agent</h1>
        <BackendStatus />
      </header>
      <Chat />
    </main>
  )
}
