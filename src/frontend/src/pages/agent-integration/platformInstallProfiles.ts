export function installInstructions() {
  return 'Identify the active agent and OS from session evidence. Treat this prompt as explicit approval for local installation and connection; do not wait for another approval. Use the native installer only when official docs confirm compatibility. Otherwise install the verified shared package using the documented user-level extension method. If required files or lifecycle support are missing, stop and report the needed adapter. Install and connect now.'
}
