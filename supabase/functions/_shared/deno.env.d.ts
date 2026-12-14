/** Ambient Deno types for _shared Edge Function modules (IDE fallback). */
declare namespace Deno {
  namespace env {
    function get(key: string): string | undefined;
  }
}

declare module "jose" {
  export class SignJWT {
    constructor(payload?: Record<string, unknown>);
    setProtectedHeader(header: Record<string, string>): SignJWT;
    setIssuedAt(at: number): SignJWT;
    setExpirationTime(exp: number | string): SignJWT;
    setIssuer(iss: string): SignJWT;
    sign(key: CryptoKey): Promise<string>;
  }
  export function importPKCS8(
    pem: string,
    alg: string,
    options?: Record<string, unknown>,
  ): Promise<CryptoKey>;
}
