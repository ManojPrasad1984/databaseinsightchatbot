import { StrictMode, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { ConfigurationError, DevelopmentApp } from './App'
import './index.css'

const root = createRoot(document.getElementById('root')!)
const mode = import.meta.env.VITE_AUTH_MODE ?? 'development'

if (mode === 'development') {
  root.render(<StrictMode><DevelopmentApp /></StrictMode>)
} else if (mode === 'entra') {
  const clientId = import.meta.env.VITE_ENTRA_CLIENT_ID
  const tenantId = import.meta.env.VITE_ENTRA_DIRECTORY_TENANT_ID
  const scope = import.meta.env.VITE_ENTRA_API_SCOPE
  if (!clientId || !tenantId || !scope) {
    root.render(<StrictMode><ConfigurationError message="Set VITE_ENTRA_CLIENT_ID, VITE_ENTRA_DIRECTORY_TENANT_ID, and VITE_ENTRA_API_SCOPE for the registered applications." /></StrictMode>)
  } else {
    void Promise.all([
      import('@azure/msal-browser'),
      import('@azure/msal-react'),
      import('./EntraApp'),
    ]).then(([msalBrowser, msalReact, entraModule]) => {
      const msal = new msalBrowser.PublicClientApplication({
        auth: {
          clientId,
          authority: `https://login.microsoftonline.com/${tenantId}`,
          redirectUri: window.location.origin,
        },
        cache: { cacheLocation: 'sessionStorage' },
      })
      root.render(createElement(
        StrictMode,
        null,
        createElement(
          msalReact.MsalProvider,
          { instance: msal },
          createElement(entraModule.default),
        ),
      ))
    }).catch(() => {
      root.render(<StrictMode><ConfigurationError message="Microsoft sign-in could not be initialized. Check the installed authentication configuration." /></StrictMode>)
    })
  }
} else {
  root.render(<StrictMode><ConfigurationError message="VITE_AUTH_MODE must be development or entra." /></StrictMode>)
}
