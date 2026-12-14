import apiFetch from '@wordpress/api-fetch';

// Client-side calls to the plugin's REST API: these paths are not pages.
export const review = (body) => apiFetch({ path: '/chatomatic/v1/admin/flow-ai/review', method: 'POST', data: body });
export const conversation = (id) => apiFetch({ path: `/chatomatic/v1/conversations/${id}` });
