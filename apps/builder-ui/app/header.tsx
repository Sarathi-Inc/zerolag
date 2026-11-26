// Who may build and publish: the owner and publisher roles.

export function canBuild(roles: string[]): boolean {
  return roles.includes("owner") || roles.includes("publisher");
}
