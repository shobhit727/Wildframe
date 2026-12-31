// Render this page on every request, so the per-request CSP nonce is applied (see the root layout).
export const dynamic = 'force-dynamic';

/*
 * The public front page (/) for visitors who are not signed in. It shows the pitch,
 * a strip of titles, the plans and sign-in / sign-up links. Some wording changes
 * depending on the result of freePlanOffered().
 */
import Link from 'next/link';
import { Logo } from '@/components/brand/Logo';
import { Character } from '@/components/cast/Character';
import { Parade } from '@/components/cast/Parade';
import { COBALT, painted } from '@/components/cast/inks';
import { CatalogueStrip } from '@/components/browse/CatalogueStrip';
import { offeredPlans } from '@/constants/plans';
import { freePlanOffered } from '@/constants/freePlan';

const STARE = painted({ ...COBALT, skin: '#ffffff', cloth: '#a9d0ff', accent: '#8a3ffc' });

/**
 * The public front page. It is built from fixed sections: the sign-up header and pitch,
 * the title strip, the studio section and the plans. The plan cards follow offeredPlans().
 */
export default function HomePage() {
  const free = freePlanOffered();
  return (
    <main className="overflow-x-clip bg-night">
      <section className="flex flex-col bg-violet lg:min-h-screen">
        <header className="wf-gutter flex h-20 items-center justify-between gap-4">
          <Link href="/" className="py-2 text-xl sm:text-2xl" aria-label="Wildframe home">
            <Logo />
          </Link>
          <nav aria-label="Account" className="flex items-center gap-1 sm:gap-2">
            <Link href="/login" className="wf-btn !px-3 text-white hover:bg-ink/20 sm:!px-5">
              Sign in
            </Link>
            <Link href="/signup" className="wf-btn wf-btn-primary max-sm:hidden">
              Create account
            </Link>
          </nav>
        </header>

        <div className="wf-gutter my-auto pb-12 pt-8 sm:pb-14">
          <h1 className="wf-display text-[clamp(2.7rem,8.6vw,9.5rem)] !leading-[0.93] text-white">
            Cartoons that aren’t afraid to say it
          </h1>
          <div className="mt-8 flex flex-col gap-6 lg:flex-row lg:items-center lg:justify-between">
            <p className="max-w-[38rem] text-lg font-medium leading-relaxed text-white sm:text-xl">
              Animated films and series, most of them rated 14+ or 16+. Satire, swearing and violence, yes. Pornography, never.
            </p>
            <Link href="/signup" className="wf-btn wf-btn-primary shrink-0 self-start !min-h-14 !px-8 !text-lg">
              {free ? 'Start watching free' : 'Get started'}
            </Link>
          </div>
        </div>
        <Parade className="max-sm:hidden" />
        <Parade width={560} className="sm:hidden" />
      </section>

      <CatalogueStrip />

      <section className="mt-16 grid overflow-hidden bg-cobalt sm:mt-24 lg:grid-cols-[7fr_5fr]">
        <div className="wf-gutter py-16 sm:py-24">
          <h2 className="wf-display text-[clamp(2.4rem,6.4vw,6.5rem)] !leading-[0.95] text-white">
            Made by studios, still theirs
          </h2>
          <p className="mt-8 max-w-xl text-lg font-medium leading-relaxed text-white sm:text-xl">
            Films and series here come from studios and professional creators. They keep ownership of what they
            make, and at least 55% of net subscription revenue is paid to them.
          </p>
        </div>
        <Character name="t17" action="dance" colours={STARE} viewBox="-90 -225 180 190" className="h-72 w-full self-end lg:h-full" />
      </section>

      <section className="wf-gutter py-16 sm:py-24">
        <h2 className="wf-display text-4xl text-white sm:text-6xl">{free ? 'Watch the ads, or pay to skip them' : 'One plan, no ads'}</h2>
        <div className={`mt-12 grid ${free ? 'md:grid-cols-2' : 'max-w-xl'}`}>
          {offeredPlans().map((plan) => (
            <div key={plan.id} className={`p-7 sm:p-9 ${plan.id === 'avod' ? 'bg-pale text-ink' : 'bg-white text-ink'}`}>
              <h3 className="text-xl font-bold">{plan.name}</h3>
              <p className="wf-display mt-3 text-5xl lg:text-6xl">{plan.price}</p>
              <p className="mt-2 min-h-6 font-semibold">{plan.period}</p>
              <p className="mt-5 max-w-sm text-lg leading-relaxed">{plan.summary}</p>
            </div>
          ))}
        </div>
        <Link href="/signup" className="wf-btn wf-btn-primary mt-10">
          Create account
        </Link>
      </section>

      <footer className="wf-gutter flex flex-col justify-between gap-4 border-t border-dark-700 py-10 text-muted sm:flex-row sm:items-center">
        <p>© {new Date().getFullYear()} Wildframe</p>
        <div className="flex gap-6">
          <Link href="/login" className="py-3 hover:text-white">Sign in</Link>
          <Link href="/signup" className="py-3 hover:text-white">Create account</Link>
        </div>
      </footer>
    </main>
  );
}
