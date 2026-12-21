import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import './index.css'

class ErrorBoundary extends React.Component<
  { children: React.ReactNode },
  { error: Error | null }
> {
  constructor(props: { children: React.ReactNode }) {
    super(props)
    this.state = { error: null }
  }
  static getDerivedStateFromError(error: Error) {
    return { error }
  }
  componentDidCatch(error: Error, info: React.ErrorInfo) {
    console.error('[CCDash ErrorBoundary]', error, info)
  }
  render() {
    if (this.state.error) {
      return (
        <div className="min-h-screen bg-[#090d16] p-8 font-mono text-xs text-red-300">
          <h1 className="text-base font-bold text-red-400">CCDash 前端渲染异常</h1>
          <pre className="mt-3 whitespace-pre-wrap rounded border border-red-800 bg-red-950/40 p-4">
            {this.state.error.message}
            {'\n\n'}
            {this.state.error.stack}
          </pre>
        </div>
      )
    }
    return this.props.children
  }
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </React.StrictMode>
)
