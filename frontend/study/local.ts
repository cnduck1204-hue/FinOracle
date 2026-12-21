// Build alias for the public, static fixture only. No auth provider or HTTP client.
import { client } from './cases'
export function useAuth() {
  return { client }
}
