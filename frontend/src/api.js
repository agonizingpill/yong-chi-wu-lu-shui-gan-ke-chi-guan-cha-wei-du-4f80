import {request} from './http.js';

export const login = data => request('/auth/login', {method:'POST',data});

export function pool(token) {
  const get = path => request(path,{token});
  const post = (path,data) => request(path,{token,data,method:'POST'});
  const put = (path,data) => request(path,{token,data,method:'PUT'});
  return {
    waves:() => get('/waves'), forms:() => get('/forms'), reports:() => get('/factors'),
    submit:data => post('/surveys',data), fit:wave_id => post('/factors',{wave_id}),
    holdout:wave_id => post('/factors/holdout',{wave_id}),
    split:(wave_id,assignments) => put(`/waves/${wave_id}/split`,{assignments}),
    approve:(id,note) => post(`/factors/${id}/approve`,{note}),
    publish:data => post('/forms/publish',data),
  };
}
