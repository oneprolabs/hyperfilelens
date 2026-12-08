export function isWebsiteEntry(params: URLSearchParams): boolean {
  return params.get('view') === 'website-entry'
}
