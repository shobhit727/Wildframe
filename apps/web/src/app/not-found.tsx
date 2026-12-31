/*
 * The 404 page: Next.js shows it for any address that has no page. It is a server
 * component with no state. It only links back to the home page and to the catalogue.
 */
import Link from 'next/link';
import { Logo } from '@/components/brand/Logo';
import { Character } from '@/components/cast/Character';

/** The page shown for an unknown address: a short message and a button back to the catalogue. */
export default function NotFound() {
  return (
    <main className="wf-gutter relative flex min-h-screen flex-col overflow-hidden bg-cobalt py-6">
      <Link href="/" className="self-start py-2 text-xl" aria-label="Wildframe home">
        <Logo />
      </Link>
      <div className="relative z-10 my-auto max-sm:pb-40">
        <h1 className="wf-display max-w-3xl text-5xl text-white sm:text-7xl">There’s nothing at this address</h1>
        <p className="mt-5 max-w-xl text-lg font-medium text-white">
          The link may be old, or the title may have been taken down.
        </p>
        <Link href="/browse" className="wf-btn wf-btn-primary mt-8">
          Browse titles
        </Link>
      </div>
      <Character name="lost" action="prowl" className="pointer-events-none absolute -bottom-3 right-0 h-48 w-auto sm:right-[6%] sm:h-[24rem] lg:h-[32rem]" />
    </main>
  );
}
