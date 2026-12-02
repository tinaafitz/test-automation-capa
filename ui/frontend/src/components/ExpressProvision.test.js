/**
 * Tests for the Express provisioning row.
 *
 * Motivating bugs:
 *  - the summary line rendered availableVersions[1] while handleSubmit sent
 *    defaultVersion, so the user was shown one version and provisioned another;
 *  - quick picks were hardcoded instead of coming from the rosa-backed list.
 */

import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

jest.mock('../config/api', () => ({
  buildApiUrl: (path) => `http://localhost:8000${path}`,
  API_ENDPOINTS: {
    VERSIONS: '/api/versions',
  },
}));

const mockFetch = jest.fn();
global.fetch = mockFetch;

// jsdom here has no webcrypto; the prefix generator needs getRandomValues.
Object.defineProperty(global, 'crypto', {
  value: { getRandomValues: (arr) => { arr[0] = 0xab; return arr; } },
  configurable: true,
});

import { ExpressProvision } from './RosaProvisionModal';

const respond = (body) => ({ ok: true, json: async () => body });

const STABLE = {
  versions: ['4.22.13', '4.22.12', '4.20.12'],
  default_version: '4.22.13',
  channel_group: 'stable',
  source: 'rosa',
};

const CANDIDATE = {
  versions: ['5.0.3', '5.0.2', '4.22.13', '4.22.12'],
  default_version: '5.0.3',
  channel_group: 'candidate',
  source: 'rosa',
};

// One quick pick per channel, each that channel's newest version (from the API).
const QUICK_PICKS = [
  { id: 'stable-latest', label: 'Stable 4.22', channelGroup: 'stable', version: '4.22.13' },
  { id: 'candidate-latest', label: 'Candidate 5.0', channelGroup: 'candidate', version: '5.0.3' },
  { id: 'nightly-latest', label: 'Nightly 5.1', channelGroup: 'nightly', version: '5.1.0-0.nightly-2026-12-02-132601' },
];

const byChannel = (url) => {
  if (url.includes('/quick-picks')) return respond({ success: true, quick_picks: QUICK_PICKS });
  return respond(url.includes('candidate') ? CANDIDATE : STABLE);
};

beforeEach(() => {
  mockFetch.mockReset();
  mockFetch.mockImplementation((url) => Promise.resolve(byChannel(url)));
});

const versionSelect = () => screen.getByLabelText('OpenShift Version');
const channelSelect = () => screen.getByLabelText('Channel');
const provisionButton = () => screen.getByRole('button', { name: /provision cluster/i });

// The version fetch disables Provision while it is in flight, so anything that
// changes the channel has to settle before a click can land.
const settled = () => waitFor(() => expect(provisionButton()).not.toBeDisabled());

const renderExpress = async (onSubmit = jest.fn()) => {
  render(<ExpressProvision onSubmit={onSubmit} />);
  await waitFor(() => expect(versionSelect()).not.toBeDisabled());
  return onSubmit;
};

describe('ExpressProvision version selection', () => {
  it('defaults to the version the API marks as default', async () => {
    await renderExpress();
    expect(versionSelect()).toHaveValue('4.22.13');
  });

  it('submits the version shown in the summary line', async () => {
    const onSubmit = await renderExpress();

    fireEvent.change(versionSelect(), { target: { value: '4.20.12' } });
    // Scoped to the summary line — the same string is also an <option>.
    expect(screen.getByText('4.20.12', { selector: 'span' })).toBeInTheDocument();

    fireEvent.click(provisionButton());
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(onSubmit.mock.calls[0][0].openShiftVersion).toBe('4.20.12');
  });

  it('refetches with the selected channel group', async () => {
    await renderExpress();
    fireEvent.change(channelSelect(), { target: { value: 'candidate' } });

    await waitFor(() =>
      expect(mockFetch).toHaveBeenCalledWith(
        'http://localhost:8000/api/versions?channel_group=candidate',
      ),
    );
  });

  it('labels pre-release builds from their version string', async () => {
    mockFetch.mockImplementation((url) =>
      Promise.resolve(respond(url.includes('/quick-picks')
        ? { quick_picks: [] }
        : { ...CANDIDATE, versions: ['5.0.0-rc.0', '4.22.13'] })),
    );
    await renderExpress();
    fireEvent.change(channelSelect(), { target: { value: 'candidate' } });

    await waitFor(() =>
      expect(screen.getByRole('option', { name: /5\.0\.0-rc\.0 \(pre-release\)/ })).toBeInTheDocument(),
    );
  });
});

describe('ExpressProvision quick picks', () => {
  it('renders one quick pick per channel from the API', async () => {
    await renderExpress();

    await waitFor(() => expect(screen.getByRole('button', { name: 'Stable 4.22' })).toBeInTheDocument());
    expect(screen.getByRole('button', { name: 'Candidate 5.0' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Nightly 5.1' })).toBeInTheDocument();
  });

  it('selects the channel and newest version for the candidate pick', async () => {
    const onSubmit = await renderExpress();
    await waitFor(() => screen.getByRole('button', { name: 'Candidate 5.0' }));

    fireEvent.click(screen.getByRole('button', { name: 'Candidate 5.0' }));
    await waitFor(() => expect(versionSelect()).toHaveValue('5.0.3'));
    expect(channelSelect()).toHaveValue('candidate');

    await settled();
    fireEvent.click(provisionButton());
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      openShiftVersion: '5.0.3',
      channelGroup: 'candidate',
    });
  });

  it('keeps the preset version through the channel refetch', async () => {
    await renderExpress();
    await waitFor(() => screen.getByRole('button', { name: 'Candidate 5.0' }));
    fireEvent.click(screen.getByRole('button', { name: 'Candidate 5.0' }));

    await waitFor(() =>
      expect(mockFetch).toHaveBeenCalledWith(
        'http://localhost:8000/api/versions?channel_group=candidate',
      ),
    );
    // The response carries default_version 5.0.3; explicit intent wins.
    expect(versionSelect()).toHaveValue('5.0.3');
  });

  it('keeps a quick-pick version that the channel list does not contain', async () => {
    mockFetch.mockImplementation((url) =>
      Promise.resolve(respond(url.includes('/quick-picks')
        ? { quick_picks: [{ id: 'x', label: 'Nightly 5.1', channelGroup: 'nightly', version: '5.1.0-0.nightly-2026-12-02-132601' }] }
        : { ...CANDIDATE, channel_group: 'nightly', versions: ['4.22.13'], default_version: '4.22.13' })),
    );
    const onSubmit = await renderExpress();
    await waitFor(() => screen.getByRole('button', { name: 'Nightly 5.1' }));

    fireEvent.click(screen.getByRole('button', { name: 'Nightly 5.1' }));
    await waitFor(() => expect(versionSelect()).toHaveValue('5.1.0-0.nightly-2026-12-02-132601'));

    await settled();
    fireEvent.click(provisionButton());
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(onSubmit.mock.calls[0][0].openShiftVersion).toBe('5.1.0-0.nightly-2026-12-02-132601');
  });
});

describe('ExpressProvision manual override', () => {
  it('accepts a version that is not in the list', async () => {
    const onSubmit = await renderExpress();

    fireEvent.change(versionSelect(), { target: { value: '__other__' } });
    fireEvent.change(screen.getByPlaceholderText('5.0.0-rc.0'), {
      target: { value: '5.0.0-rc.1' },
    });

    fireEvent.click(provisionButton());
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(onSubmit.mock.calls[0][0].openShiftVersion).toBe('5.0.0-rc.1');
  });

  it('blocks submission on a malformed version', async () => {
    const onSubmit = await renderExpress();

    fireEvent.change(versionSelect(), { target: { value: '__other__' } });
    fireEvent.change(screen.getByPlaceholderText('5.0.0-rc.0'), {
      target: { value: 'abc' },
    });

    expect(provisionButton()).toBeDisabled();
    expect(screen.getByText(/Use x\.y\.z or x\.y\.z-rc\.N/)).toBeInTheDocument();
    expect(onSubmit).not.toHaveBeenCalled();
  });
});

describe('ExpressProvision degraded version list', () => {
  it('warns when the backend could not reach rosa or OCM', async () => {
    mockFetch.mockImplementation((url) =>
      Promise.resolve(url.includes('/quick-picks')
        ? respond({ quick_picks: [] })
        : respond({ ...STABLE, versions: [], source: 'error', error: 'connection refused' })),
    );
    await renderExpress();

    expect(screen.getByText(/Couldn't load versions: connection refused/)).toBeInTheDocument();
  });

  it('surfaces a fetch failure instead of submitting a guessed version', async () => {
    mockFetch.mockRejectedValue(new Error('network down'));
    const onSubmit = jest.fn();
    render(<ExpressProvision onSubmit={onSubmit} />);

    await waitFor(() => expect(screen.getByText(/Couldn't load versions/)).toBeInTheDocument());
    expect(provisionButton()).toBeDisabled();
    expect(onSubmit).not.toHaveBeenCalled();
  });
});

describe('ExpressProvision pre-release channel guard', () => {
  it('offers to switch a pre-release onto the candidate channel', async () => {
    await renderExpress();

    fireEvent.change(versionSelect(), { target: { value: '__other__' } });
    fireEvent.change(screen.getByPlaceholderText('5.0.0-rc.0'), {
      target: { value: '5.0.0-rc.0' },
    });

    expect(screen.getByText(/needs the candidate channel/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /switch to candidate/i }));
    await waitFor(() => expect(channelSelect()).toHaveValue('candidate'));
  });
});
