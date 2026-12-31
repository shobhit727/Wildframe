'use client';

/*
 * The /account page: four tabs (Profile, Subscription, Preferences, Devices).
 * The data comes from the user, profile, subscription, device and preference APIs.
 * Profile edits are only sent for fields the viewer really changed. Removing a
 * device or changing a preference takes effect at once on the server.
 */
import { isLoadFailure } from '@/utils/loadFailure';
import { hasPaidPlan, isCancellationPending, noPlanText, pendingCancellationText } from '@/utils/billing';
import { useRef, useState } from 'react';
import { useUser } from '@/hooks';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { apiClient } from '@/api/client';
import { HomeShell } from '@/components/layout/HomeShell';
import { ProfileSkeleton } from '@/components/common/Skeleton';
import { toast } from 'sonner';
import { LoadError } from '@/components/common/LoadError';
import Link from 'next/link';
import * as Tabs from '@radix-ui/react-tabs';
import { PLANS, planName } from '@/constants/plans';
import { freePlanOffered } from '@/constants/freePlan';

/**
 * The account page. It shows the signed-in viewer's profile, plan, settings and
 * registered devices, and lets them edit the profile fields and toggle preferences.
 */
export default function AccountPage() {
  const user = useUser();
  const queryClient = useQueryClient();
  const [editingProfile, setEditingProfile] = useState(false);
  const [formData, setFormData] = useState({
    firstName: '',
    lastName: '',
    email: '',
    bio: '',
    phone_number: '',
    country: '',
  });
  const editBaselineRef = useRef({
    bio: '',
    phone_number: '',
    country: '',
  });

  const userId = user?.id;

  const { data: profile } = useQuery({
    queryKey: ['profile', userId],
    queryFn: () => (userId ? apiClient.getProfile(userId) : Promise.reject(new Error('no user'))),
    enabled: !!userId,
  });

  // Adjust form state when server data arrives — done during render (the
  // React-endorsed "adjust state when props change" pattern) so the new
  // state is committed without an extra effect-driven render pass.
  const [syncedKey, setSyncedKey] = useState<string | null>(null);
  const syncKey = user ? `${user.id}:${profile?.id ?? 'none'}` : null;
  if (user && syncKey && syncKey !== syncedKey) {
    setSyncedKey(syncKey);
    setFormData((p) => ({
      firstName: user.firstName,
      lastName: user.lastName,
      email: user.email,
      bio: p.bio || profile?.bio || '',
      phone_number: p.phone_number || profile?.phone_number || '',
      country: p.country || profile?.country || '',
    }));
  }

  const { data: subscription, isLoading: subLoading, error: subError } = useQuery({
    queryKey: ['billing-subscription', userId],
    queryFn: () => (userId ? apiClient.getSubscription(userId) : Promise.reject(new Error('no user'))),
    enabled: !!userId,
  });

  const { data: devices, error: devicesError, refetch: refetchDevices } = useQuery({
    queryKey: ['devices', userId],
    queryFn: () => (userId ? apiClient.getDevices(userId) : Promise.reject(new Error('no user'))),
    enabled: !!userId,
  });

  const { data: preferences } = useQuery({
    queryKey: ['preferences', userId],
    queryFn: () => (userId ? apiClient.getPreferences(userId) : Promise.reject(new Error('no user'))),
    enabled: !!userId,
  });

  const updateProfileMutation = useMutation({
    mutationFn: (data: Record<string, unknown>) => apiClient.updateProfile(userId!, data),
    onSuccess: () => {
      toast.success('Profile updated');
      setEditingProfile(false);
      queryClient.invalidateQueries({ queryKey: ['profile'] });
    },
    onError: () => toast.error('Failed to update profile'),
  });

  const beginProfileEdit = () => {
    // Capture the values at edit start so Save can distinguish real edits from a no-op.
    editBaselineRef.current = {
      bio: formData.bio,
      phone_number: formData.phone_number,
      country: formData.country,
    };
    setEditingProfile(true);
  };

  const cancelProfileEdit = () => {
    const before = editBaselineRef.current;
    if (before) setFormData((form) => ({ ...form, ...before }));
    setEditingProfile(false);
  };

  // Saves only the profile fields the viewer changed since they pressed Edit.
  const handleSaveProfile = () => {
    // Step 1: refuse to save until the profile has loaded.
    if (!profile) {
      // Never submit an incomplete form when the source profile has not loaded.
      toast.error('Profile is not available for editing');
      return;
    }

    const editableFields = ['bio', 'phone_number', 'country'] as const;
    const changedFields = editableFields.filter(
      (field) => formData[field] !== editBaselineRef.current[field],
    );

    if (changedFields.length === 0) {
      // Avoid sending a destructive no-op payload when nothing was explicitly edited.
      toast.info('No profile changes to save');
      return;
    }

    const payload = Object.fromEntries(
      changedFields.map((field) => [field, formData[field]]),
    );
    updateProfileMutation.mutate(payload);
  };

  const updatePrefsMutation = useMutation({
    mutationFn: (data: Record<string, unknown>) => apiClient.updatePreferences(userId!, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['preferences'] });
    },
    onError: () => toast.error('Failed to update preference'),
  });

  const togglePref = (key: string, value: boolean, label: string) => {
    updatePrefsMutation.mutate(
      { [key]: value },
      { onSuccess: () => toast.success(`${label} turned ${value ? 'on' : 'off'}`) },
    );
  };

  // Only settings that something acts on: the watch page reads this one.
  const prefItems = [
    { key: 'autoplay_next_episode', label: 'Autoplay next episode', desc: 'Play the next episode when the current one ends' },
  ];

  const removeDeviceMutation = useMutation({
    mutationFn: (id: string) => apiClient.removeDevice(id),
    onSuccess: () => {
      toast.success('Device removed');
      queryClient.invalidateQueries({ queryKey: ['devices'] });
    },
    onError: () => toast.error('Could not remove the device'),
  });

  if (!user) {
    return (
      <HomeShell>
        <div className="wf-gutter max-w-4xl pt-28">
          <ProfileSkeleton />
        </div>
      </HomeShell>
    );
  }

  const plan = PLANS.find((p) => p.id === subscription?.tier);
  const noPlan =
    !!subscription && !freePlanOffered() && !hasPaidPlan(subscription) && !isCancellationPending(subscription);
  const facts = [
    ['Country', profile?.country || formData.country],
    ['Language', languageName(profile?.language || preferences?.language)],
    ['Phone number', profile?.phone_number],
    ['Bio', profile?.bio],
    [
      'Member since',
      profile?.created_at
        ? new Date(profile.created_at).toLocaleDateString(undefined, { month: 'long', year: 'numeric' })
        : '',
    ],
  ] as const;

  return (
    <HomeShell>
      <div className="wf-gutter pb-20 pt-28">
        <h1 className="wf-display text-4xl text-white sm:text-5xl">Account</h1>

        <Tabs.Root defaultValue="profile" className="mt-10 grid gap-8 lg:grid-cols-[13rem_minmax(0,44rem)] lg:gap-16">
          <Tabs.List
            aria-label="Account sections"
            className="wf-row flex gap-1 self-start overflow-x-auto lg:flex-col lg:overflow-visible"
          >
            {[
              { value: 'profile', label: 'Profile' },
              { value: 'subscription', label: 'Subscription' },
              { value: 'preferences', label: 'Preferences' },
              { value: 'devices', label: 'Devices' },
            ].map((tab) => (
              <Tabs.Trigger
                key={tab.value}
                value={tab.value}
                className="shrink-0 rounded-lg px-4 py-2.5 text-left text-base font-medium text-muted transition-colors hover:text-white data-[state=active]:bg-dark-800 data-[state=active]:text-white"
              >
                {tab.label}
              </Tabs.Trigger>
            ))}
          </Tabs.List>

          <div>
            <Tabs.Content value="profile">
              <div className="flex flex-wrap items-center gap-5">
                {profile?.avatar_url ? (
                  <img src={profile.avatar_url} alt="" className="h-20 w-20 rounded-full object-cover" />
                ) : (
                  <div className="grid h-20 w-20 place-items-center rounded-full bg-pale text-2xl font-bold text-ink">
                    {user.firstName[0]}{user.lastName[0]}
                  </div>
                )}
                <div className="min-w-0 flex-1">
                  <h2 className="wf-heading text-2xl text-white">{user.firstName} {user.lastName}</h2>
                  <p className="break-words text-muted">{user.email}</p>
                  {user.emailVerified && <p className="text-sm text-pale">Email verified</p>}
                </div>
                {!editingProfile && (
                  <button
                    type="button"
                    onClick={beginProfileEdit}
                    disabled={!profile}
                    className="wf-btn wf-btn-quiet"
                    title={!profile ? 'Profile data must load before editing' : undefined}
                  >
                    Edit
                  </button>
                )}
              </div>

              {editingProfile ? (
                <form
                  className="mt-8 space-y-5"
                  onSubmit={(e) => {
                    e.preventDefault();
                    handleSaveProfile();
                  }}
                >
                  <div>
                    <label htmlFor="profile-bio" className="wf-label">Bio</label>
                    <textarea
                      id="profile-bio"
                      value={formData.bio}
                      onChange={(e) => setFormData((p) => ({ ...p, bio: e.target.value }))}
                      rows={3}
                      className="wf-input"
                    />
                  </div>
                  <div className="grid gap-5 sm:grid-cols-2">
                    <div>
                      <label htmlFor="profile-phone" className="wf-label">Phone number</label>
                      <input
                        id="profile-phone"
                        type="tel"
                        autoComplete="tel"
                        value={formData.phone_number}
                        onChange={(e) => setFormData((p) => ({ ...p, phone_number: e.target.value }))}
                        className="wf-input"
                      />
                    </div>
                    <div>
                      <label htmlFor="profile-country" className="wf-label">Country</label>
                      <input
                        id="profile-country"
                        type="text"
                        autoComplete="country-name"
                        value={formData.country}
                        onChange={(e) => setFormData((p) => ({ ...p, country: e.target.value }))}
                        className="wf-input"
                      />
                    </div>
                  </div>
                  <div className="flex gap-3">
                    <button type="submit" disabled={updateProfileMutation.isPending} className="wf-btn wf-btn-primary">
                      {updateProfileMutation.isPending ? 'Saving...' : 'Save'}
                    </button>
                    <button type="button" onClick={cancelProfileEdit} className="wf-btn wf-btn-quiet">
                      Cancel
                    </button>
                  </div>
                </form>
              ) : (
                <dl className="mt-8 divide-y divide-dark-700 border-y border-dark-700">
                  {facts.map(([label, value]) => (
                    <div key={label} className="grid gap-1 py-4 sm:grid-cols-[12rem_1fr]">
                      <dt className="text-muted">{label}</dt>
                      <dd className={value ? 'text-white' : 'text-muted'}>{value || 'Not added'}</dd>
                    </div>
                  ))}
                </dl>
              )}
            </Tabs.Content>

            <Tabs.Content value="subscription">
              {subLoading ? (
                <div className="shimmer h-32 rounded-xl" />
              ) : isLoadFailure(subError) ? (
                <p role="alert" className="text-lg text-muted">
                  We couldn’t load your subscription. Reload the page to try again.
                </p>
              ) : noPlan ? (
                <p className="text-lg text-muted">{noPlanText(subscription)}</p>
              ) : subscription ? (
                <>
                  <h2 className="wf-heading text-2xl text-white">{planName(subscription.tier)}</h2>
                  <p className="mt-1 text-lg text-dark-100">
                    {subscription.monthly_price && subscription.tier !== 'avod' ? (
                      <>
                        ${subscription.monthly_price} <span className="text-muted">a month</span>
                      </>
                    ) : (
                      plan?.price
                    )}
                  </p>
                  {plan && <p className="mt-3 max-w-lg leading-relaxed text-muted">{plan.summary}</p>}
                  {isCancellationPending(subscription) && (
                    <p className="mt-3 text-white">
                      {pendingCancellationText(subscription.access_ends_at)}
                    </p>
                  )}
                  <p className="mt-3 text-muted">
                    Status:{' '}
                    <span className={subscription.is_active ? 'text-pale' : 'text-red-400'}>
                      {subscription.is_active ? 'active' : 'inactive'}
                    </span>
                  </p>
                </>
              ) : (
                <p className="text-lg text-muted">No active subscription</p>
              )}
              <Link href="/billing" className={`wf-btn mt-6 ${noPlan ? 'wf-btn-primary' : 'wf-btn-quiet'}`}>
                {noPlan ? 'See plans' : 'Change plan'}
              </Link>
            </Tabs.Content>

            <Tabs.Content value="preferences">
              <ul className="divide-y divide-dark-700 border-y border-dark-700">
                {prefItems.map((item) => {
                  const value = Boolean((preferences as Record<string, unknown> | undefined)?.[item.key]);
                  return (
                    <li key={item.key} className="flex items-center justify-between gap-6 py-5">
                      <div>
                        <p className="font-semibold text-white">{item.label}</p>
                        <p className="text-sm text-muted">{item.desc}</p>
                      </div>
                      <button
                        type="button"
                        role="switch"
                        aria-checked={value}
                        disabled={!preferences}
                        onClick={() => togglePref(item.key, !value, item.label)}
                        className={`relative h-8 w-14 shrink-0 rounded-full transition-colors ${value ? 'bg-brand' : 'bg-dark-600'}`}
                        aria-label={`Toggle ${item.label}`}
                      >
                        <span
                          className={`absolute left-1 top-1 h-6 w-6 rounded-full transition-transform ${
                            value ? 'translate-x-6 bg-ink' : 'bg-white'
                          }`}
                        />
                      </button>
                    </li>
                  );
                })}
              </ul>
            </Tabs.Content>

            <Tabs.Content value="devices">
              {devicesError && !devices ? (
                <LoadError what="your devices" onRetry={() => refetchDevices()} />
              ) : !devices || devices.length === 0 ? (
                <p className="text-lg text-muted">No devices are registered to this account.</p>
              ) : (
                <ul className="divide-y divide-dark-700 border-y border-dark-700">
                  {devices.map((device) => (
                    <li key={device.id} className="flex items-center justify-between gap-6 py-5">
                      <div className="min-w-0">
                        <p className="font-semibold text-white">{device.device_name || device.device_type}</p>
                        <p className="flex flex-wrap gap-x-3 text-sm text-muted">
                          {device.is_active && <span className="text-pale">Active</span>}
                          {device.is_trusted && <span>Trusted</span>}
                          {device.last_active_at && (
                            <span>Last used {new Date(device.last_active_at).toLocaleDateString()}</span>
                          )}
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={() => removeDeviceMutation.mutate(device.id)}
                        disabled={removeDeviceMutation.isPending}
                        className="wf-btn wf-btn-quiet"
                        aria-label={`Remove ${device.device_name || device.device_type}`}
                      >
                        Remove
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </Tabs.Content>
          </div>
        </Tabs.Root>
      </div>
    </HomeShell>
  );
}

/** "en" -> "English", in the viewer's own language; unknown codes pass through. */
function languageName(code?: string | null): string {
  if (!code) return '';
  try {
    return new Intl.DisplayNames(undefined, { type: 'language' }).of(code) ?? code;
  } catch {
    return code;
  }
}
