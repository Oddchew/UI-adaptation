import { EditorAccessibilityProvider } from './accessibility/EditorAccessibilityProvider'
import { EditorShell } from './editor/EditorShell'

export default function App() {
  return (
    <EditorAccessibilityProvider>
      <EditorShell />
    </EditorAccessibilityProvider>
  )
}