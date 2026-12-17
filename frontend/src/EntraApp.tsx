import { useCallback, useEffect, useMemo } from 'react'
import { InteractionRequiredAuthError } from '@azure/msal-browser'
import type { AccountInfo } from '@azure/msal-browser'
import { useMsal } from '@azure/msal-react'
import { App, ConfigurationError } from './App'

export default function EntraApp() {
  const { instance, accounts } = useMsal()
  const account: AccountInfo | null = instance.getActiveAccount() ?? accounts[0] ?? null
  const clientId = import.meta.env.VITE_ENTRA_CLIENT_ID
  const scope = import.meta.env.VITE_ENTRA_API_SCOPE

  useEffect(() => {
    if (!instance.getActiveAccount() && accounts[0]) instance.setActiveAccount(accounts[0])
  }, [accounts, instance])

  const signIn = useCallback(async () => {
    const result = await instance.loginPopup({ scopes: [scope] })
    if (result.account) instance.setActiveAccount(result.account)
  }, [instance, scope])
  const signOut = useCallback(async () => {
    await instance.logoutPopup({ account: account ?? undefined })
    instance.setActiveAccount(null)
  }, [account, instance])
  const getHeaders = useCallback(async () => {
    if (!account) throw new Error('Sign in with Microsoft to continue.')
    try {
      const result = await instance.acquireTokenSilent({ account, scopes: [scope] })
      return { Authorization: `Bearer ${result.accessToken}` }
    } catch (reason) {
      if (reason instanceof InteractionRequiredAuthError) {
        const result = await instance.acquireTokenPopup({ account, scopes: [scope] })
        return { Authorization: `Bearer ${result.accessToken}` }
      }
      throw reason
    }
  }, [account, instance, scope])
  const auth = useMemo(() => ({
    mode: 'entra' as const,
    identity: account?.username ?? null,
    getHeaders,
    signIn,
    signOut,
  }), [account, getHeaders, signIn, signOut])

  if (!clientId || !scope) {
    return <ConfigurationError message="Set VITE_ENTRA_CLIENT_ID and VITE_ENTRA_API_SCOPE for the registered single-page application." />
  }
  return <App auth={auth} key={account?.homeAccountId ?? 'signed-out'} />
}
